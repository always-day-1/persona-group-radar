"""发版脚本与市场打包/脱敏/Ed25519 签名门禁单元测试。"""
import base64
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_release():
    spec = importlib.util.spec_from_file_location("group_radar_release", ROOT / "scripts" / "release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release = _load_release()


def _generate_temp_ed25519_key(tmp_dir, name="test-market.pem"):
    """在临时目录离线生成测试用 Ed25519 私钥，绝不落入仓库。"""
    key_path = pathlib.Path(tmp_dir) / name
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    os.chmod(key_path, 0o600)
    _, pub_str, kid = release.public_key_from_private_pem(key_path)
    return key_path, pub_str, kid


def _copy_minimal_repo(tmp_dir, *, readme_public_key=None):
    dst = pathlib.Path(tmp_dir) / "repo"
    for name in ("bin", "src", "web", "scripts", "e2e"):
        shutil.copytree(
            ROOT / name,
            dst / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    # 隔离发版测试仓只放轻量冒烟单测，验证 release.py 确实执行 unittest 门禁而不重复跑 5 遍全量业务单测
    (dst / "tests").mkdir(parents=True, exist_ok=True)
    (dst / "tests" / "test_smoke.py").write_text(
        "import unittest\n\n\nclass SmokeTest(unittest.TestCase):\n"
        "    def test_ok(self):\n        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    for name in ("persona-extension.json", "README.md", "LICENSE", "CONTRIBUTING.md", ".gitignore"):
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, dst / name)
    os.chmod(dst / "bin" / "group-radar", 0o755)
    if readme_public_key is not None:
        readme_path = dst / "README.md"
        text = readme_path.read_text(encoding="utf-8")
        if release.ED25519_PUB_RE.search(text):
            text = release.ED25519_PUB_RE.sub(readme_public_key, text)
        else:
            text += f"\n\nPublic key: `{readme_public_key}`\n"
        readme_path.write_text(text, encoding="utf-8")
    return dst


class SemverTests(unittest.TestCase):
    def test_valid_beta_and_stable_versions(self):
        self.assertEqual(release.parse_version("0.5.0-beta.1"), (0, 5, 0, "beta.1"))
        self.assertEqual(release.parse_version("0.5.1-beta.1"), (0, 5, 1, "beta.1"))
        self.assertEqual(release.parse_version("0.5.0"), (0, 5, 0, ""))
        self.assertEqual(release.compare_versions("0.4.2", "0.5.0-beta.1"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.1", "0.5.0-beta.2"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.2", "0.5.0-beta.10"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.10", "0.5.0"), -1)
        self.assertEqual(release.compare_versions("0.5.0", "0.5.1-beta.1"), -1)
        self.assertEqual(release.compare_versions("0.5.1-beta.1", "0.5.1"), -1)

    def test_invalid_versions_rejected(self):
        for bad in ("0.5", "v0.5.0", "0.5.0+build1", "0.5.0-beta.01", "01.0.0", ""):
            with self.assertRaises(ValueError, msg=bad):
                release.parse_version(bad)


class SanitizerTests(unittest.TestCase):
    def test_blocks_company_and_personal_patterns_dynamically(self):
        # 通过十六进制动态构造测试样例，确保测试文件自身不含任何敏感字面量
        pem_hdr = "-----BEGIN " + bytes.fromhex("50524956415445204b4559").decode() + "-----"
        raw_pkcs8_b64 = bytes.fromhex("4d43344341514177425159444b32567742434945").decode() + "A" * 24
        cases = [
            (bytes.fromhex("6279746564616e6365").decode(), "company_identifier"),
            (bytes.fromhex("6c61726b6f6666696365").decode(), "company_identifier"),
            (bytes.fromhex("74746563").decode(), "company_identifier"),
            (bytes.fromhex("626f652e6578616d706c65").decode(), "company_identifier"),
            (bytes.fromhex("646f7579696e").decode(), "company_identifier"),
            (bytes.fromhex("79696e6b61697975").decode(), "personal_or_machine_identifier"),
            (bytes.fromhex("2f6461746130302f").decode() + "tmp", "personal_or_machine_identifier"),
            (".".join(("10", "0", "1", "9")), "disallowed_ipv4"),
            ("alice" + "@" + "corp-private.invalid", "disallowed_email"),
            ("oc_" + "a1b2c3d4e5f6a7b8", "feishu_real_id"),
            ("cli_" + "a1b2c3d4e5f6a7b8", "feishu_real_id"),
            (bytes.fromhex("436f2d417574686f7265642d4279").decode() + ": Bot <bot@example.com>", "co_authored_by"),
            ("ghp_" + "A" * 24, "secret_or_key"),
            (pem_hdr, "secret_or_key"),
            (raw_pkcs8_b64, "secret_or_key"),
        ]
        for sample, expected_rule in cases:
            rules = {r for r, _ in release.scan_text(sample)}
            self.assertIn(expected_rule, rules, f"expected {expected_rule} to trigger")

    def test_allows_safe_public_samples_including_ed25519_public_key(self):
        safe = "\n".join([
            "https://github.com/always-day-1/persona-group-radar",
            "http://127.0.0.1:8080/health",
            "~/.persona/extensions/data/larkx/larkx.db",
            "https://notes.example.com/demo",
            "user@example.com",
            release.MARKET_PUBLIC_KEY,
            release.MARKET_KEY_ID,
        ])
        self.assertEqual(release.scan_text(safe), [])

    def test_git_identity_allows_noreply_and_blocks_corporate(self):
        self.assertEqual(
            release.scan_text("12345+demo" + "@" + "users.noreply.github.com", allow_git_identity=True),
            [],
        )
        corp_email = "dev@" + bytes.fromhex("6279746564616e6365").decode() + ".com"
        rules = {r for r, _ in release.scan_text(corp_email, allow_git_identity=True)}
        self.assertIn("company_identifier", rules)
        self.assertIn("disallowed_email", rules)


class EnvelopeSigningTests(unittest.TestCase):
    def test_configured_public_key_matches_key_id(self):
        raw = release.parse_signing_key(release.MARKET_PUBLIC_KEY)
        self.assertEqual(len(raw), 32)
        self.assertEqual(release.compute_key_id(raw), release.MARKET_KEY_ID)

    def test_sign_unwrap_verify_and_reject_tampering(self):
        with tempfile.TemporaryDirectory(prefix="group-radar-sig-test-") as tmp:
            key1, pub1, kid1 = _generate_temp_ed25519_key(tmp, "k1.pem")
            key2, pub2, kid2 = _generate_temp_ed25519_key(tmp, "k2.pem")
            self.assertNotEqual(kid1, kid2)

            payload_obj = {
                "market_version": 1,
                "name": "Test Market",
                "extensions": [],
            }
            payload_bytes = (json.dumps(payload_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

            # 单密钥签名与验签
            envelope, pubs = release.sign_catalog_payload(payload_bytes, [key1])
            self.assertEqual(pubs, [pub1])
            self.assertEqual(set(envelope.keys()), {"payload", "signatures"})
            self.assertEqual(envelope["payload"], payload_bytes.decode("utf-8"))
            self.assertEqual(len(envelope["signatures"]), 1)
            self.assertEqual(envelope["signatures"][0]["alg"], "ed25519")
            self.assertEqual(envelope["signatures"][0]["key_id"], kid1)

            raw_env = json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")

            # 1. 带正确公钥解包验签通过
            parsed, unwrapped_bytes, meta = release.unwrap_catalog_bytes(
                raw_env, expected_public_keys=[pub1], require_signed=True
            )
            self.assertEqual(parsed, payload_obj)
            self.assertEqual(unwrapped_bytes, payload_bytes)
            self.assertTrue(meta["signed"])
            self.assertEqual(meta["verified_key"], pub1)
            self.assertEqual(meta["verified_key_id"], kid1)

            # 2. 不传公钥时也能正常解包结构（兼容未配置公钥的客户端）
            parsed_no_key, _, meta_no_key = release.unwrap_catalog_bytes(raw_env)
            self.assertEqual(parsed_no_key, payload_obj)
            self.assertTrue(meta_no_key["signed"])
            self.assertIsNone(meta_no_key["verified_key"])

            # 3. 错误公钥必拒签
            with self.assertRaises(ValueError):
                release.unwrap_catalog_bytes(raw_env, expected_public_keys=[pub2], require_signed=True)

            # 4. 篡改 payload 任意单字符（包括末尾空格）带公钥必拒签
            tampered_env = dict(envelope)
            tampered_env["payload"] = envelope["payload"] + " "
            tampered_raw = json.dumps(tampered_env, ensure_ascii=False).encode("utf-8")
            with self.assertRaises(ValueError):
                release.unwrap_catalog_bytes(tampered_raw, expected_public_keys=[pub1], require_signed=True)

            tampered_name = dict(envelope)
            tampered_name["payload"] = envelope["payload"].replace("Test Market", "Evil Market")
            with self.assertRaises(ValueError):
                release.unwrap_catalog_bytes(
                    json.dumps(tampered_name).encode("utf-8"),
                    expected_public_keys=[pub1],
                    require_signed=True,
                )

            # 5. 篡改签名数据必拒签
            bad_sig = bytearray(base64.b64decode(envelope["signatures"][0]["sig"]))
            bad_sig[0] ^= 0xFF
            tampered_sig_env = {
                "payload": envelope["payload"],
                "signatures": [{
                    "alg": "ed25519",
                    "key_id": kid1,
                    "sig": base64.b64encode(bytes(bad_sig)).decode("ascii"),
                }],
            }
            with self.assertRaises(ValueError):
                release.unwrap_catalog_bytes(
                    json.dumps(tampered_sig_env).encode("utf-8"),
                    expected_public_keys=[pub1],
                    require_signed=True,
                )

            # 6. 非法信封附加字段必拒绝
            extra_field_env = dict(envelope, extra="bad")
            with self.assertRaises(ValueError):
                release.unwrap_catalog_bytes(json.dumps(extra_field_env).encode("utf-8"))

            # 7. 双密钥轮换签名：任一受信任公钥均可验签通过
            rot_env, _ = release.sign_catalog_payload(payload_bytes, [key1, key2])
            rot_raw = json.dumps(rot_env).encode("utf-8")
            _, _, m1 = release.unwrap_catalog_bytes(rot_raw, expected_public_keys=[pub1], require_signed=True)
            _, _, m2 = release.unwrap_catalog_bytes(rot_raw, expected_public_keys=[pub2], require_signed=True)
            self.assertEqual(m1["verified_key_id"], kid1)
            self.assertEqual(m2["verified_key_id"], kid2)

    def test_plain_catalog_backward_compat_and_require_signed(self):
        plain = json.dumps({"market_version": 1, "name": "Plain", "extensions": []}).encode("utf-8")
        obj, raw, meta = release.unwrap_catalog_bytes(plain)
        self.assertEqual(obj["name"], "Plain")
        self.assertEqual(raw, plain)
        self.assertFalse(meta["signed"])

        with self.assertRaises(ValueError):
            release.unwrap_catalog_bytes(plain, require_signed=True)

    def test_rejects_private_key_placed_inside_repo(self):
        with tempfile.TemporaryDirectory(prefix="group-radar-key-guard-") as tmp:
            repo = pathlib.Path(tmp) / "repo"
            repo.mkdir()
            inside_key, _, _ = _generate_temp_ed25519_key(repo, "leaked.pem")
            with self.assertRaises(ValueError):
                release._resolve_sign_keys([str(inside_key)], repo)


class EndToEndReleaseTests(unittest.TestCase):
    def test_unsigned_backward_compatible_release_and_immutability(self):
        with tempfile.TemporaryDirectory(prefix="group-radar-release-test-") as tmp:
            dst = _copy_minimal_repo(tmp)
            env_backup = os.environ.pop(release.SIGN_KEY_ENV, None)
            try:
                # 无私钥时向后兼容，输出明文索引
                rc = release.main(["--root", str(dst), "--version", "0.5.0-beta.1"])
                self.assertEqual(rc, 0)

                arc = dst / "packages" / "group-radar" / "0.5.0-beta.1" / "group-radar-0.5.0-beta.1.tar.gz"
                self.assertTrue(arc.is_file())
                index_obj = release.loads_strict((dst / "persona-extensions.json").read_bytes())
                self.assertNotIn("payload", index_obj)
                self.assertEqual(index_obj["market_version"], 1)
                entry = index_obj["extensions"][0]
                self.assertEqual(entry["manifest"]["version"], "0.5.0-beta.1")
                self.assertNotIn("tags", entry["manifest"])
                self.assertEqual(entry["tags"], ["飞书", "群聊", "话题总结"])
                self.assertEqual(entry["packages"][0]["url"], "packages/group-radar/0.5.0-beta.1/group-radar-0.5.0-beta.1.tar.gz")
                self.assertEqual(entry["packages"][0]["sha256"], release.sha256_file(arc))
                self.assertEqual(entry["packages"][0]["size"], arc.stat().st_size)

                # 同版本重复发布必须拒绝覆盖
                with self.assertRaises(RuntimeError):
                    release.main(["--root", str(dst), "--version", "0.5.0-beta.1"])

                # 降级版本必须拒绝
                with self.assertRaises(RuntimeError):
                    release.main(["--root", str(dst), "--version", "0.4.9"])

                # 递增到 0.5.0-beta.2 保留历史归档与 releases 条目
                rc2 = release.main(["--root", str(dst), "--version", "0.5.0-beta.2"])
                self.assertEqual(rc2, 0)
                arc2 = dst / "packages" / "group-radar" / "0.5.0-beta.2" / "group-radar-0.5.0-beta.2.tar.gz"
                self.assertTrue(arc.is_file())
                self.assertTrue(arc2.is_file())
                idx2 = release.loads_strict((dst / "persona-extensions.json").read_bytes())
                self.assertEqual(idx2["extensions"][0]["manifest"]["version"], "0.5.0-beta.2")
                self.assertEqual(len(idx2["extensions"][0]["releases"]), 1)
                self.assertEqual(idx2["extensions"][0]["releases"][0]["manifest"]["version"], "0.5.0-beta.1")
            finally:
                if env_backup is not None:
                    os.environ[release.SIGN_KEY_ENV] = env_backup

    def test_signed_release_via_cli_and_env_scan_check_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory(prefix="group-radar-signed-e2e-") as tmp:
            key_path, pub_str, kid = _generate_temp_ed25519_key(tmp, "market.pem")
            dst = _copy_minimal_repo(tmp, readme_public_key=pub_str)

            # 1. 先发布未签名 0.5.0-beta.1，模拟历史明文市场
            env_backup = os.environ.pop(release.SIGN_KEY_ENV, None)
            try:
                rc1 = release.main(["--root", str(dst), "--version", "0.5.0-beta.1"])
                self.assertEqual(rc1, 0)
                arc_v1 = dst / "packages" / "group-radar" / "0.5.0-beta.1" / "group-radar-0.5.0-beta.1.tar.gz"
                v1_sha = release.sha256_file(arc_v1)

                # 2. 通过 --sign-key 发布带 Ed25519 信封签名的 0.5.1-beta.1
                rc2 = release.main([
                    "--root", str(dst),
                    "--version", "0.5.1-beta.1",
                    "--sign-key", str(key_path),
                ])
                self.assertEqual(rc2, 0)

                # 0.5.0-beta.1 历史归档未被修改
                self.assertEqual(release.sha256_file(arc_v1), v1_sha)
                arc_v2 = dst / "packages" / "group-radar" / "0.5.1-beta.1" / "group-radar-0.5.1-beta.1.tar.gz"
                self.assertTrue(arc_v2.is_file())

                # persona-extensions.json 为合法信封，解包包含 0.5.1-beta.1 与历史 0.5.0-beta.1
                raw_index = (dst / "persona-extensions.json").read_bytes()
                outer = release.loads_strict(raw_index)
                self.assertEqual(set(outer.keys()), {"payload", "signatures"})
                self.assertEqual(outer["signatures"][0]["key_id"], kid)
                unwrapped, _, meta = release.unwrap_catalog_bytes(
                    raw_index, expected_public_keys=[pub_str], require_signed=True
                )
                self.assertTrue(meta["signed"])
                self.assertEqual(unwrapped["extensions"][0]["manifest"]["version"], "0.5.1-beta.1")
                self.assertEqual(unwrapped["extensions"][0]["releases"][0]["manifest"]["version"], "0.5.0-beta.1")

                # 3. --check-only 与 --scan-only 自动读取 README 公钥并验签通过
                self.assertEqual(release.main(["--root", str(dst), "--check-only"]), 0)
                self.assertEqual(release.main(["--root", str(dst), "--scan-only"]), 0)

                # 4. 通过环境变量 GROUP_RADAR_SIGN_KEY 发布下一版 0.5.1-beta.2（从已有信封平滑续发）
                os.environ[release.SIGN_KEY_ENV] = str(key_path)
                rc3 = release.main(["--root", str(dst), "--version", "0.5.1-beta.2"])
                self.assertEqual(rc3, 0)
                unwrapped3, _, _ = release.unwrap_catalog_bytes(
                    (dst / "persona-extensions.json").read_bytes(),
                    expected_public_keys=[pub_str],
                    require_signed=True,
                )
                self.assertEqual(unwrapped3["extensions"][0]["manifest"]["version"], "0.5.1-beta.2")
                self.assertEqual(
                    [r["manifest"]["version"] for r in unwrapped3["extensions"][0]["releases"]],
                    ["0.5.1-beta.1", "0.5.0-beta.1"],
                )

                # 5. 篡改信封 payload 内容后，--scan-only 与 --check-only 均必须拒签失败
                bad_outer = release.loads_strict((dst / "persona-extensions.json").read_bytes())
                bad_outer["payload"] = bad_outer["payload"] + "\n"
                (dst / "persona-extensions.json").write_text(
                    json.dumps(bad_outer, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    release.main(["--root", str(dst), "--scan-only"])
                with self.assertRaises(ValueError):
                    release.main(["--root", str(dst), "--check-only"])
            finally:
                os.environ.pop(release.SIGN_KEY_ENV, None)
                if env_backup is not None:
                    os.environ[release.SIGN_KEY_ENV] = env_backup


if __name__ == "__main__":
    unittest.main()
