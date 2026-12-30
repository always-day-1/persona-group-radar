"""发版脚本与市场打包/脱敏门禁单元测试。"""
import importlib.util
import json
import os
import pathlib
import shutil
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_release():
    spec = importlib.util.spec_from_file_location("group_radar_release", ROOT / "scripts" / "release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


release = _load_release()


class SemverTests(unittest.TestCase):
    def test_valid_beta_and_stable_versions(self):
        self.assertEqual(release.parse_version("0.5.0-beta.1"), (0, 5, 0, "beta.1"))
        self.assertEqual(release.parse_version("0.5.0"), (0, 5, 0, ""))
        self.assertEqual(release.compare_versions("0.4.2", "0.5.0-beta.1"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.1", "0.5.0-beta.2"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.2", "0.5.0-beta.10"), -1)
        self.assertEqual(release.compare_versions("0.5.0-beta.10", "0.5.0"), -1)
        self.assertEqual(release.compare_versions("0.5.0", "0.5.1"), -1)

    def test_invalid_versions_rejected(self):
        for bad in ("0.5", "v0.5.0", "0.5.0+build1", "0.5.0-beta.01", "01.0.0", ""):
            with self.assertRaises(ValueError, msg=bad):
                release.parse_version(bad)


class SanitizerTests(unittest.TestCase):
    def test_blocks_company_and_personal_patterns_dynamically(self):
        # 通过十六进制动态构造测试样例，确保测试文件自身不含任何敏感字面量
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
        ]
        for sample, expected_rule in cases:
            rules = {r for r, _ in release.scan_text(sample)}
            self.assertIn(expected_rule, rules, f"expected {expected_rule} to trigger")

    def test_allows_safe_public_samples(self):
        safe = "\n".join([
            "https://github.com/always-day-1/persona-group-radar",
            "http://127.0.0.1:8080/health",
            "~/.persona/extensions/data/larkx/larkx.db",
            "https://notes.example.com/demo",
            "user@example.com",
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


class EndToEndReleaseTests(unittest.TestCase):
    def test_release_builds_immutable_archive_and_valid_index(self):
        with tempfile.TemporaryDirectory(prefix="group-radar-release-test-") as tmp:
            dst = pathlib.Path(tmp) / "repo"
            for name in ("bin", "src", "web", "scripts", "tests", "e2e"):
                shutil.copytree(
                    ROOT / name,
                    dst / name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "test_release.py"),
                )
            for name in ("persona-extension.json", "README.md", "LICENSE", "CONTRIBUTING.md", ".gitignore"):
                if (ROOT / name).is_file():
                    shutil.copy2(ROOT / name, dst / name)
            os.chmod(dst / "bin" / "group-radar", 0o755)

            # 首次发布 0.5.0-beta.1
            rc = release.main(["--root", str(dst), "--version", "0.5.0-beta.1"])
            self.assertEqual(rc, 0)

            arc = dst / "packages" / "group-radar" / "0.5.0-beta.1" / "group-radar-0.5.0-beta.1.tar.gz"
            self.assertTrue(arc.is_file())
            index_obj = release.loads_strict((dst / "persona-extensions.json").read_bytes())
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

            # 递增到 0.5.0-beta.2 可正常发布且保留历史归档
            rc2 = release.main(["--root", str(dst), "--version", "0.5.0-beta.2"])
            self.assertEqual(rc2, 0)
            arc2 = dst / "packages" / "group-radar" / "0.5.0-beta.2" / "group-radar-0.5.0-beta.2.tar.gz"
            self.assertTrue(arc.is_file())
            self.assertTrue(arc2.is_file())


if __name__ == "__main__":
    unittest.main()
