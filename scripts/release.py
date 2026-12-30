#!/usr/bin/env python3
"""认知空间（Group Radar）Persona 扩展市场一键发版与门禁脚本（仅依赖 Python 标准库与 OpenSSL CLI）。

用法：
  python3 scripts/release.py --version 0.5.1-beta.1 --sign-key ~/.config/always-day-1/group-radar-market.pem
  GROUP_RADAR_SIGN_KEY=~/.config/always-day-1/group-radar-market.pem python3 scripts/release.py --version 0.5.1-beta.1
  python3 scripts/release.py --sign-only --sign-key ~/.config/always-day-1/group-radar-market.pem
  python3 scripts/release.py --check-only           只读校验（双脱敏 + 信封验签 + 归档不可变 + 索引/归档一致性 + 全量单测）
  python3 scripts/release.py --scan-only            双脱敏扫描（工作树 + Git 历史 + 全归档）并校验信封签名与公钥
"""
import argparse
import base64
import binascii
import gzip
import hashlib
import io
import ipaddress
import json
import os
import pathlib
import posixpath
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

MARKET_VERSION = 1
MARKET_NAME = "认知空间（Group Radar）"
MARKET_DESCRIPTION = "Persona 飞书群聊话题整理扩展市场（Beta）"
MARKET_HOMEPAGE = "https://github.com/always-day-1/persona-group-radar"
MARKET_PUBLIC_KEY = "ed25519:peJu6+XGofMMPkvuOJb9WpNPgT1NWiERdkvk0pzzDVs="
MARKET_KEY_ID = "5a1e5fc7e781b62f"
SIGN_KEY_ENV = "GROUP_RADAR_SIGN_KEY"
PUBLIC_KEY_ENV = "GROUP_RADAR_PUBLIC_KEY"

INDEX_MAX_BYTES = 4 << 20
PACKAGE_MAX_BYTES = 200 << 20
TAGS_MAX_COUNT = 16
TAG_MAX_LEN = 24
MARKET_NAME_MAX_LEN = 60
MAX_SIGNATURES = 16
MAX_RELEASES = 16
SIGNATURE_FIELDS = frozenset({"alg", "key_id", "sig"})
RELEASE_FIELDS = frozenset({"manifest", "packages", "l10n"})
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")

SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
MANIFEST_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
KEY_ID_RE = re.compile(r"^[0-9a-f]{16}$")
ED25519_PUB_RE = re.compile(r"ed25519:[A-Za-z0-9+/]{43}=")
JUNK_NAMES = {".DS_Store", "__pycache__", ".pytest_cache"}
SKIP_WORKTREE_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "dist"}


def _decode_hex_list(items):
    return [bytes.fromhex(h).decode("utf-8") for h in items]


# ---------------------------------------------------------------------------
# 双脱敏规则定义（所有受限词采用十六进制编码，确保脚本自身零字面量命中）
# ---------------------------------------------------------------------------

_COMPANY_SUB_HEX = (
    "6279746564", "6279746564616e6365", "62797465696e746c",
    "6c61726b6f6666696365", "636f64652e6279746564", "62797465746f73",
    "766f6c63656e67696e65", "74746563", "746f757469616f",
    "646f7579696e", "e5ad97e88a82e8b7b3e58aa8", "e5ad97e88a82",
    "6279746564636c69", "636f72706c696e6b", "6d6565676f",
    "73757065722d72656c6179", "73757065725f72656c6179", "6d6167706965",
    "6865726472", "6373652d666c6f77", "6167656e74626f78",
    "626f746d7578", "6c61726b7375697465", "66656973687563646e",
    "62797465746563682e696e666f", "646d6974", "746f6e676b65",
)
_COMPANY_WORD_HEX = ("626f65",)
_PERSONAL_SUB_HEX = (
    "79696e6b61697975", "796b792d776f726b7370616365", "2f6461746130302f",
    "6e33372d", "31302e33372e", "323232",
    "e6aeb7e587afe5ae87", "e587afe5ae87", "e5b08fe9b2b8e9b1bc",
    "e5bc80e5bf83e5869ce59cba", "e781b5e6b4bbe691b8e9b1bc",
)
_PERSONAL_HANDLE_HEX = ("776a796b79",)
_PERSONAL_WORD_HEX = ("796b79",)
_COAUTHOR_HEX = ("636f2d617574686f7265642d6279",)
# PKCS #8 Ed25519 私钥 DER 的标准 Base64 前缀（防裸粘贴）
_PKCS8_ED25519_B64_PREFIX = bytes.fromhex("4d43344341514177425159444b32567742434945").decode("ascii")

_COMPANY_RE = re.compile(
    "|".join(
        [re.escape(w) for w in _decode_hex_list(_COMPANY_SUB_HEX)]
        + [r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9]|[^._-]*[A-Za-z]{4})" for w in _decode_hex_list(_COMPANY_WORD_HEX)]
        + [r"\b" + re.escape(w) + r"(?:i18n|[._-]|\b)" for w in _decode_hex_list(_COMPANY_WORD_HEX)]
    ),
    re.IGNORECASE,
)
_PERSONAL_RE = re.compile(
    "|".join(
        [re.escape(w) for w in _decode_hex_list(_PERSONAL_SUB_HEX)]
        + [r"(?<![A-Za-z0-9_])" + re.escape(w) + r"(?![A-Za-z0-9_])" for w in _decode_hex_list(_PERSONAL_WORD_HEX)]
        + [r"/(?:home|Users)/[A-Za-z0-9._-]+(?:/|\b)"]
    ),
    re.IGNORECASE,
)
_PERSONAL_HANDLE_RE = re.compile(
    "|".join(re.escape(w) for w in _decode_hex_list(_PERSONAL_HANDLE_HEX)),
    re.IGNORECASE,
)
_COAUTHOR_RE = re.compile(
    "|".join(r"\b" + re.escape(w) + r"\b" for w in _decode_hex_list(_COAUTHOR_HEX)),
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?![A-Za-z0-9_-])")
_IPV4_RE = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])")
_IPV6_RE = re.compile(r"(?<![\w:])(?:[a-f0-9]{0,4}:){2,7}[a-f0-9]{0,4}(?:%[\w.-]+)?(?![\w:])", re.IGNORECASE)
_FEISHU_ID_RE = re.compile(r"\b(?:oc|ou|cli)_[a-f0-9]{12,}\b", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*\x50RIVATE KEY-----"
    r"|\b\x50RIVATE\s+KEY\b"
    r"|" + re.escape(_PKCS8_ED25519_B64_PREFIX) + r"[A-Za-z0-9+/]{16,}"
    r"|\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,})"
    r"|\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|ya29\.[0-9A-Za-z_.-]{20,})"
    r"|\b(?:xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,})"
    r"|\b(?:ssh-rsa|ssh-ed25519)\s+AAAA[A-Za-z0-9+/]{40,}={0,3}"
)
_CRED_ASSIGN_RE = re.compile(
    r"""(?<![\w-])["']?(?:api[_-]?key|api[_-]?secret|access[_-]?token|auth[_-]?token|"""
    r"""refresh[_-]?token|client[_-]?secret|secret[_-]?key|private[_-]?key|password)["']?\s*[:=]\s*"""
    r"""["']([A-Za-z0-9][A-Za-z0-9_./+=-]{11,})["']""",
    re.IGNORECASE,
)

ALLOWED_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "example.net"})
ALLOWED_GIT_EMAIL_DOMAINS = ALLOWED_EMAIL_DOMAINS | frozenset({"users.noreply.github.com", "github.com"})
ALLOWED_IPV4 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)
ALLOWED_IPV6 = tuple(ipaddress.ip_network(cidr) for cidr in ("::/128", "::1/128", "2001:db8::/32"))
ALLOWED_CRED_PLACEHOLDERS = frozenset({"placeholder", "example-token", "your-api-key", "changeme12345"})


# ---------------------------------------------------------------------------
# 语义化版本解析与比较（对齐 nwverse/persona server/internal/extension/version.go）
# ---------------------------------------------------------------------------

def parse_version(version):
    if not isinstance(version, str) or len(version) > 96:
        raise ValueError("版本号必须是长度不超过 96 的字符串")
    m = SEMVER_RE.fullmatch(version)
    if not m:
        raise ValueError(f"非法版本号 {version!r}：须符合 MAJOR.MINOR.PATCH[-prerelease]，不允许 +build")
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre = m.group(4) or ""
    if pre:
        for part in pre.split("."):
            if part.isdigit() and len(part) > 1 and part.startswith("0"):
                raise ValueError(f"非法预发布标识 {version!r}：数字段不允许前导零")
    return (major, minor, patch, pre)


def compare_versions(a, b):
    """返回 -1 / 0 / 1，语义与 Persona Go 版 Version.Compare 完全一致。"""
    amaj, amin, apat, apre = parse_version(a)
    bmaj, bmin, bpat, bpre = parse_version(b)
    if (amaj, amin, apat) != (bmaj, bmin, bpat):
        return -1 if (amaj, amin, apat) < (bmaj, bmin, bpat) else 1
    if apre == bpre:
        return 0
    if not apre:
        return 1
    if not bpre:
        return -1
    as_parts, bs_parts = apre.split("."), bpre.split(".")
    for ap, bp in zip(as_parts, bs_parts):
        a_num, b_num = ap.isdigit(), bp.isdigit()
        if a_num and b_num:
            ai, bi = int(ap), int(bp)
            if ai != bi:
                return -1 if ai < bi else 1
        elif a_num:
            return -1
        elif b_num:
            return 1
        elif ap != bp:
            return -1 if ap < bp else 1
    if len(as_parts) == len(bs_parts):
        return 0
    return -1 if len(as_parts) < len(bs_parts) else 1


# ---------------------------------------------------------------------------
# 严格 JSON 解析（拒绝重复键、NaN/Infinity 与孤立代理项，对齐 Persona strictJSON）
# ---------------------------------------------------------------------------

def _no_duplicate_keys(pairs):
    seen = set()
    out = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError(f"JSON 存在重复键：{k!r}")
        seen.add(k)
        out[k] = v
    return out


def _reject_json_constant(value):
    raise ValueError(f"JSON 不允许非标准数值常量：{value!r}")


def _check_no_unpaired_surrogates(text):
    i = 0
    n = len(text)
    while i + 1 < n:
        if text[i] != "\\":
            i += 1
            continue
        if text[i + 1] != "u":
            i += 2
            continue
        if i + 6 > n:
            raise ValueError("JSON 包含不完整的 \\u 转义")
        code = int(text[i + 2 : i + 6], 16)
        i += 6
        if 0xDC00 <= code <= 0xDFFF:
            raise ValueError("JSON 包含孤立低代理项")
        if 0xD800 <= code <= 0xDBFF:
            if i + 6 > n or text[i : i + 2] != "\\u":
                raise ValueError("JSON 包含孤立高代理项")
            low = int(text[i + 2 : i + 6], 16)
            if not (0xDC00 <= low <= 0xDFFF):
                raise ValueError("JSON 包含非法代理对")
            i += 6


def loads_strict(raw):
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8")
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError("JSON 输入必须是 UTF-8 bytes 或字符串")
    _check_no_unpaired_surrogates(text)
    return json.loads(
        text,
        object_pairs_hook=_no_duplicate_keys,
        parse_constant=_reject_json_constant,
    )


def _write_file_atomic(path, data_bytes, mode=0o644):
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=".group-radar-tmp-",
            delete=False,
        ) as handle:
            tmp_path = pathlib.Path(handle.name)
            handle.write(data_bytes)
            handle.flush()
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


# ---------------------------------------------------------------------------
# Ed25519 信封签名与验签（与 Persona Go market_sig.go / sign-index 100% 兼容）
# ---------------------------------------------------------------------------

def parse_signing_key(key_str):
    if not isinstance(key_str, str):
        raise ValueError("签名公钥必须是 ed25519:<base64> 字符串")
    trimmed = key_str.strip()
    if not trimmed.startswith("ed25519:"):
        raise ValueError("签名公钥必须以 ed25519: 开头")
    b64 = trimmed[len("ed25519:") :]
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("签名公钥 Base64 编码无效") from exc
    if len(raw) != 32:
        raise ValueError("Ed25519 公钥解码后必须为 32 bytes")
    return raw


def format_signing_key(raw_pub):
    if not isinstance(raw_pub, (bytes, bytearray)) or len(raw_pub) != 32:
        raise ValueError("Ed25519 公钥原始数据必须为 32 bytes")
    return "ed25519:" + base64.b64encode(bytes(raw_pub)).decode("ascii")


def compute_key_id(raw_pub):
    if not isinstance(raw_pub, (bytes, bytearray)) or len(raw_pub) != 32:
        raise ValueError("Ed25519 公钥原始数据必须为 32 bytes")
    return hashlib.sha256(bytes(raw_pub)).hexdigest()[:16]


def key_id_from_public_key(key_str):
    return compute_key_id(parse_signing_key(key_str))


def _run_openssl(*args):
    try:
        res = subprocess.run(
            ["openssl", *map(str, args)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        # 绝不向外暴露路径或 OpenSSL 原始诊断信息
        raise ValueError(f"OpenSSL 调用失败：{args[0]}") from exc
    if res.returncode != 0:
        raise ValueError(f"OpenSSL 操作未通过：{args[0]}")
    return res.stdout


def public_key_from_private_pem(pem_path):
    path = pathlib.Path(pem_path).expanduser().resolve()
    if not path.is_file():
        raise ValueError("指定的签名密钥文件不存在或不是普通文件")
    der = _run_openssl("pkey", "-in", str(path), "-pubout", "-outform", "DER")
    if len(der) != len(ED25519_SPKI_PREFIX) + 32 or not der.startswith(ED25519_SPKI_PREFIX):
        raise ValueError("签名密钥必须是有效的 PKCS #8 PEM Ed25519 私钥")
    raw_pub = der[len(ED25519_SPKI_PREFIX) :]
    return raw_pub, format_signing_key(raw_pub), compute_key_id(raw_pub)


def validate_signature_object(sig_obj):
    if not isinstance(sig_obj, dict):
        raise ValueError("signatures 条目必须是 JSON 对象")
    if set(sig_obj.keys()) != SIGNATURE_FIELDS:
        raise ValueError("signatures 条目必须且仅能包含 alg、key_id、sig 三个字段")
    if sig_obj.get("alg") != "ed25519":
        raise ValueError("signatures.alg 必须为 ed25519")
    kid = sig_obj.get("key_id")
    if not isinstance(kid, str) or not KEY_ID_RE.fullmatch(kid):
        raise ValueError("signatures.key_id 必须是 16 位小写十六进制字符串")
    sig_b64 = sig_obj.get("sig")
    if not isinstance(sig_b64, str) or not sig_b64:
        raise ValueError("signatures.sig 必须是非空 Base64 字符串")
    try:
        raw_sig = base64.b64decode(sig_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("signatures.sig Base64 编码无效") from exc
    if len(raw_sig) != 64:
        raise ValueError("Ed25519 签名长度必须为 64 bytes")
    return raw_sig


def verify_ed25519_signature(payload_bytes, sig_obj, public_key_str):
    raw_pub = parse_signing_key(public_key_str)
    raw_sig = validate_signature_object(sig_obj)
    expected_kid = compute_key_id(raw_pub)
    if sig_obj["key_id"] != expected_kid:
        raise ValueError(f"签名 key_id 不匹配：信封={sig_obj['key_id']}，公钥={expected_kid}")
    pub_pem = (
        b"-----BEGIN PUBLIC KEY-----\n"
        + base64.encodebytes(ED25519_SPKI_PREFIX + raw_pub)
        + b"-----END PUBLIC KEY-----\n"
    )
    with tempfile.TemporaryDirectory(prefix="group-radar-verify-sig-") as tmp:
        d = pathlib.Path(tmp)
        pub_file = d / "pub.pem"
        payload_file = d / "payload.bin"
        sig_file = d / "sig.bin"
        pub_file.write_bytes(pub_pem)
        payload_file.write_bytes(payload_bytes)
        sig_file.write_bytes(raw_sig)
        _run_openssl(
            "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_file),
            "-rawin", "-in", str(payload_file), "-sigfile", str(sig_file),
        )


def sign_catalog_payload(payload_bytes, pem_paths):
    if isinstance(pem_paths, (str, os.PathLike)):
        pem_paths = [pem_paths]
    if not pem_paths or len(pem_paths) > MAX_SIGNATURES:
        raise ValueError(f"签名密钥数量必须在 1..{MAX_SIGNATURES} 之间")
    if isinstance(payload_bytes, str):
        payload_bytes = payload_bytes.encode("utf-8")
    payload_obj = loads_strict(payload_bytes)
    if not isinstance(payload_obj, dict) or payload_obj.get("market_version") != MARKET_VERSION:
        raise ValueError("待签名 payload 必须是 market_version=1 的合法索引 JSON")

    signatures = []
    pub_keys = []
    seen_kids = set()
    with tempfile.TemporaryDirectory(prefix="group-radar-sign-") as tmp:
        payload_file = pathlib.Path(tmp) / "payload.bin"
        fd = os.open(str(payload_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload_bytes)

        for pem_path in pem_paths:
            _, pub_str, kid = public_key_from_private_pem(pem_path)
            if kid in seen_kids:
                raise ValueError(f"重复提供相同公钥的签名密钥：{kid}")
            seen_kids.add(kid)
            raw_sig = _run_openssl(
                "pkeyutl", "-sign", "-inkey", str(pathlib.Path(pem_path).expanduser().resolve()),
                "-rawin", "-in", str(payload_file),
            )
            if len(raw_sig) != 64:
                raise ValueError("生成的 Ed25519 签名长度异常")
            sig_obj = {
                "alg": "ed25519",
                "key_id": kid,
                "sig": base64.b64encode(raw_sig).decode("ascii"),
            }
            verify_ed25519_signature(payload_bytes, sig_obj, pub_str)
            signatures.append(sig_obj)
            pub_keys.append(pub_str)

    envelope = {
        "payload": payload_bytes.decode("utf-8"),
        "signatures": signatures,
    }
    encoded = (json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    # 立即按 Persona 解包语义自检
    for pub_str in pub_keys:
        unwrap_catalog_bytes(encoded, expected_public_keys=[pub_str], require_signed=True)
    return envelope, pub_keys


def unwrap_catalog_bytes(raw_bytes, *, expected_public_keys=None, require_signed=False):
    """兼容解包明文与 {"payload","signatures"} 信封版 persona-extensions.json。

    返回 (index_obj, payload_bytes, sig_meta)。
    当传入 expected_public_keys 时，强制要求信封签名并通过 Ed25519 密码学验签。
    """
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    if len(raw_bytes) > INDEX_MAX_BYTES:
        raise ValueError(f"persona-extensions.json 超过 {INDEX_MAX_BYTES} bytes 上限")
    outer = loads_strict(raw_bytes)
    if not isinstance(outer, dict):
        raise ValueError("persona-extensions.json 顶层必须是 JSON 对象")

    normalized_keys = None
    if expected_public_keys:
        normalized_keys = [format_signing_key(parse_signing_key(k)) for k in expected_public_keys]

    has_payload = "payload" in outer
    has_signatures = "signatures" in outer
    if has_payload or has_signatures:
        if not (has_payload and has_signatures) or set(outer.keys()) != {"payload", "signatures"}:
            raise ValueError("签名信封必须且仅能包含 payload 与 signatures 两个顶层字段")
        payload_text = outer["payload"]
        if not isinstance(payload_text, str):
            raise ValueError("签名信封 payload 必须是 UTF-8 JSON 字符串")
        payload_bytes = payload_text.encode("utf-8")
        index_obj = loads_strict(payload_bytes)
        if not isinstance(index_obj, dict):
            raise ValueError("签名信封解包后的 payload 必须是 JSON 对象")

        sigs = outer["signatures"]
        if not isinstance(sigs, list) or not (1 <= len(sigs) <= MAX_SIGNATURES):
            raise ValueError(f"签名信封 signatures 必须是长度 1..{MAX_SIGNATURES} 的列表")
        for s in sigs:
            validate_signature_object(s)

        verified_key = None
        verified_key_id = None
        if normalized_keys:
            for pub_key in normalized_keys:
                kid = key_id_from_public_key(pub_key)
                for s in sigs:
                    if s["key_id"] != kid:
                        continue
                    try:
                        verify_ed25519_signature(payload_bytes, s, pub_key)
                    except ValueError:
                        continue
                    verified_key = pub_key
                    verified_key_id = kid
                    break
                if verified_key is not None:
                    break
            if verified_key is None:
                raise ValueError("persona-extensions.json Ed25519 签名验证失败（公钥不匹配或 payload 已被篡改）")

        return index_obj, payload_bytes, {
            "signed": True,
            "signatures": sigs,
            "verified_key": verified_key,
            "verified_key_id": verified_key_id or sigs[0]["key_id"],
        }

    if require_signed or normalized_keys:
        raise ValueError("要求已签名信封格式的 persona-extensions.json，但当前为明文未签名索引")
    return outer, raw_bytes, {
        "signed": False,
        "signatures": [],
        "verified_key": None,
        "verified_key_id": None,
    }


def extract_readme_public_keys(root):
    readme_path = pathlib.Path(root) / "README.md"
    if not readme_path.is_file():
        return []
    text = readme_path.read_text(encoding="utf-8", errors="replace")
    keys = []
    seen = set()
    for match in ED25519_PUB_RE.findall(text):
        try:
            canonical = format_signing_key(parse_signing_key(match))
        except ValueError:
            continue
        if canonical not in seen:
            seen.add(canonical)
            keys.append(canonical)
    return keys


def _resolve_public_keys(root, cli_public_keys=None, *, for_signed_envelope=False):
    keys = list(cli_public_keys or [])
    if not keys:
        env_keys = os.environ.get(PUBLIC_KEY_ENV, "").strip()
        if env_keys:
            keys = [part.strip() for part in re.split(r"[\s,]+", env_keys) if part.strip()]
    if keys:
        return [format_signing_key(parse_signing_key(k)) for k in keys]
    if not for_signed_envelope:
        return None
    readme_keys = extract_readme_public_keys(root)
    if readme_keys:
        return readme_keys
    return [MARKET_PUBLIC_KEY]


def _resolve_sign_keys(cli_sign_keys, root):
    raw_keys = list(cli_sign_keys or [])
    if not raw_keys:
        env_val = os.environ.get(SIGN_KEY_ENV, "").strip()
        if env_val:
            if os.pathsep in env_val and not pathlib.Path(env_val).expanduser().exists():
                raw_keys = [p.strip() for p in env_val.split(os.pathsep) if p.strip()]
            else:
                raw_keys = [env_val]
    if not raw_keys:
        return []
    repo_root = pathlib.Path(root).resolve()
    resolved = []
    for item in raw_keys:
        key_path = pathlib.Path(item).expanduser().resolve()
        try:
            key_path.relative_to(repo_root)
        except ValueError:
            pass
        else:
            raise ValueError("私钥文件严禁存放在 Git 仓库目录内，请移至仓库外并设置 0600 权限")
        if not key_path.is_file():
            raise ValueError("指定的签名密钥文件不存在")
        resolved.append(key_path)
    return resolved


def verify_catalog_envelope(root, *, expected_public_keys=None, require_signed=False):
    """校验根目录 persona-extensions.json 的信封结构、Ed25519 签名与公钥一致性。"""
    root = pathlib.Path(root).resolve()
    index_path = root / "persona-extensions.json"
    if not index_path.is_file():
        if require_signed or expected_public_keys:
            raise ValueError("缺少 persona-extensions.json")
        return None, None, {"signed": False, "signatures": [], "verified_key": None, "verified_key_id": None}

    raw_bytes = index_path.read_bytes()
    outer = loads_strict(raw_bytes)
    is_envelope = isinstance(outer, dict) and ("payload" in outer or "signatures" in outer)
    keys = _resolve_public_keys(
        root,
        cli_public_keys=expected_public_keys,
        for_signed_envelope=is_envelope or require_signed,
    )
    index_obj, payload_bytes, meta = unwrap_catalog_bytes(
        raw_bytes,
        expected_public_keys=keys,
        require_signed=require_signed,
    )
    if index_obj.get("market_version") != MARKET_VERSION:
        raise ValueError("persona-extensions.json: market_version 必须为 1")
    return index_obj, payload_bytes, meta


# ---------------------------------------------------------------------------
# 双脱敏扫描器（命中后仅输出规则标签与位置，绝不回显明文）
# ---------------------------------------------------------------------------

def _is_blocked_ipv4(text):
    parts = [int(p) for p in text.split(".")]
    if max(parts) > 255:
        return False
    addr = ipaddress.IPv4Address(bytes(parts))
    return not any(addr in net for net in ALLOWED_IPV4)


def _is_blocked_ipv6(text):
    try:
        addr = ipaddress.IPv6Address(text.split("%", 1)[0])
    except ValueError:
        return False
    return not any(addr in net for net in ALLOWED_IPV6)


def scan_text(text, *, allow_git_identity=False):
    """返回 [(rule_label, line_no), ...]，绝不包含命中明文。"""
    hits = []
    email_domains = ALLOWED_GIT_EMAIL_DOMAINS if allow_git_identity else ALLOWED_EMAIL_DOMAINS
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line:
            continue
        if _COMPANY_RE.search(line):
            hits.append(("company_identifier", lineno))
        if _PERSONAL_RE.search(line):
            hits.append(("personal_or_machine_identifier", lineno))
        if not allow_git_identity and _PERSONAL_HANDLE_RE.search(line):
            hits.append(("personal_handle_in_content", lineno))
        if _COAUTHOR_RE.search(line):
            hits.append(("co_authored_by", lineno))
        if _FEISHU_ID_RE.search(line):
            hits.append(("feishu_real_id", lineno))
        if _SECRET_RE.search(line):
            hits.append(("secret_or_key", lineno))
        for m in _CRED_ASSIGN_RE.finditer(line):
            if m.group(1).lower() not in ALLOWED_CRED_PLACEHOLDERS:
                hits.append(("credential_assignment", lineno))
                break
        for m in _EMAIL_RE.finditer(line):
            if m.group(1).lower() not in email_domains:
                hits.append(("disallowed_email", lineno))
                break
        for m in _IPV4_RE.finditer(line):
            if _is_blocked_ipv4(m.group(0)):
                hits.append(("disallowed_ipv4", lineno))
                break
        for m in _IPV6_RE.finditer(line):
            if _is_blocked_ipv6(m.group(0)):
                hits.append(("disallowed_ipv6", lineno))
                break
    return hits


def _safe_label(label):
    return "[REDACTED_PATH]" if scan_text(label) else label


def _decode_bytes(data):
    enc = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
    return data.decode(enc, errors="replace")


class Sanitizer:
    def __init__(self, root):
        self.root = pathlib.Path(root).resolve()
        self.findings = []
        self.worktree_files = 0
        self.archive_files = 0
        self.archives_scanned = 0
        self.commits_scanned = 0
        self._blob_cache = {}

    def record(self, source, rule, line=None):
        loc = f"{_safe_label(source)}:{line}" if line is not None else _safe_label(source)
        self.findings.append((loc, rule))

    def scan_blob(self, source, data, *, allow_git_identity=False):
        for rule, line in scan_text(_decode_bytes(data), allow_git_identity=allow_git_identity):
            self.record(source, rule, line)

    def scan_name(self, source, name):
        for rule, _ in scan_text(name):
            self.record(source, f"{rule}_in_path")

    def scan_directory(self, base_dir, *, prefix="", skip_dirs=(), is_archive=False):
        base = pathlib.Path(base_dir).resolve()
        for parent, dirs, files in os.walk(str(base)):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
            for name in sorted(dirs + files):
                if name in skip_dirs:
                    continue
                path = pathlib.Path(parent) / name
                rel = path.relative_to(base).as_posix()
                label = f"{prefix}{rel}"
                self.scan_name(label, name)
                st = path.lstat()
                if stat.S_ISDIR(st.st_mode):
                    continue
                if is_archive:
                    self.archive_files += 1
                else:
                    self.worktree_files += 1
                if stat.S_ISLNK(st.st_mode):
                    target = os.readlink(str(path))
                    self.scan_blob(label, os.fsencode(target))
                    try:
                        path.resolve().relative_to(base)
                    except (OSError, RuntimeError, ValueError):
                        self.record(label, "symlink_escapes_root")
                elif stat.S_ISREG(st.st_mode):
                    if not is_archive and path.suffix == ".gz" and path.name.endswith(".tar.gz"):
                        self.scan_archive(path, rel)
                    else:
                        self.scan_blob(label, path.read_bytes())
                else:
                    self.record(label, "unsupported_file_type")

    def scan_archive(self, archive_path, label=None):
        archive_path = pathlib.Path(archive_path)
        label = label or archive_path.name
        self.archives_scanned += 1
        with tempfile.TemporaryDirectory(prefix="group-radar-scan-") as tmp:
            unpack_tar_gz(archive_path, pathlib.Path(tmp))
            self.scan_directory(tmp, prefix=f"archive:{label}::", is_archive=True)

    def _git(self, *args):
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(self.root), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        ).stdout

    def scan_git(self, *, base=None, tip="HEAD", initial=False):
        if not (self.root / ".git").exists():
            return
        # 1. 扫描暂存区
        for entry in self._git("ls-files", "--stage", "-z").split(b"\0"):
            if not entry:
                continue
            record, path_bytes = entry.split(b"\t", 1)
            mode, oid, _ = record.decode("ascii").split(" ")
            path_str = os.fsdecode(path_bytes)
            if mode == "160000":
                self.record(f"index:{path_str}", "unscanned_submodule")
                continue
            self.scan_name(f"index:{path_str}", path_str)
            if not path_str.endswith(".tar.gz"):
                self._scan_git_blob(f"index:{path_str}", oid)

        # 2. 若尚无提交则直接返回
        if not self._git("rev-list", "--all", "--max-count=1").strip():
            return

        revs = [tip]
        if base and not initial:
            revs = [tip, "--not", base]
        commits = self._git("rev-list", *revs).decode("ascii").splitlines()
        seen_trees = set()
        for sha in commits:
            self.commits_scanned += 1
            short = sha[:12]
            tree, an, ae, cn, ce, msg = self._git(
                "show", "-s", "--format=%T%x00%an%x00%ae%x00%cn%x00%ce%x00%B", sha
            ).split(b"\0", 5)
            self.scan_blob(f"commit:{short}:author_name", an, allow_git_identity=True)
            self.scan_blob(f"commit:{short}:committer_name", cn, allow_git_identity=True)
            for role, email_bytes in (("author_email", ae), ("committer_email", ce)):
                email_str = email_bytes.decode("utf-8", errors="replace").strip()
                if not _EMAIL_RE.fullmatch(email_str):
                    self.record(f"commit:{short}:{role}", "invalid_git_email", 1)
                self.scan_blob(f"commit:{short}:{role}", email_bytes, allow_git_identity=True)
            self.scan_blob(f"commit:{short}:message", msg, allow_git_identity=False)
            if tree in seen_trees:
                continue
            seen_trees.add(tree)
            for entry in self._git("ls-tree", "-rz", sha).split(b"\0"):
                if not entry:
                    continue
                record, path_bytes = entry.split(b"\t", 1)
                _, kind, oid = record.decode("ascii").split(" ")
                path_str = os.fsdecode(path_bytes)
                if kind != "blob":
                    self.record(f"commit:{short}:{path_str}", "unscanned_submodule")
                    continue
                self.scan_name(f"commit:{short}:{path_str}", path_str)
                if not path_str.endswith(".tar.gz"):
                    self._scan_git_blob(f"commit:{short}:{path_str}", oid)

    def _scan_git_blob(self, source, oid):
        if oid not in self._blob_cache:
            data = self._git("cat-file", "blob", oid)
            self._blob_cache[oid] = scan_text(_decode_bytes(data))
        for rule, line in self._blob_cache[oid]:
            self.record(source, rule, line)


# ---------------------------------------------------------------------------
# 打包、解包与市场索引一致性校验
# ---------------------------------------------------------------------------

def is_junk_name(name):
    return name in JUNK_NAMES or name.startswith("._") or name.endswith((".pyc", ".pyo", "~"))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_build_module(root):
    import importlib.util
    build_path = pathlib.Path(root) / "scripts" / "build.py"
    spec = importlib.util.spec_from_file_location("group_radar_build", build_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sync_source_manifest(root, version=None):
    root = pathlib.Path(root).resolve()
    build_py = root / "scripts" / "build.py"
    if version is not None:
        parse_version(version)
        src_text = build_py.read_text(encoding="utf-8")
        new_text, count = re.subn(
            r'^VERSION\s*=\s*"[^"]+"',
            f'VERSION = "{version}"',
            src_text,
            count=1,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise RuntimeError("未能更新 scripts/build.py 中的 VERSION 常量")
        build_py.write_text(new_text, encoding="utf-8")
    mod = load_build_module(root)
    raw_manifest = mod.manifest(version=version)
    text = json.dumps(raw_manifest, ensure_ascii=False, indent=2) + "\n"
    (root / "persona-extension.json").write_text(text, encoding="utf-8")
    return raw_manifest


def validate_tags(tags):
    if not isinstance(tags, list) or len(tags) > TAGS_MAX_COUNT:
        raise ValueError(f"tags 必须是列表且不超过 {TAGS_MAX_COUNT} 项")
    for t in tags:
        if not isinstance(t, str) or not (1 <= len(t) <= TAG_MAX_LEN):
            raise ValueError(f"tag {t!r} 长度须在 1..{TAG_MAX_LEN} 之间")


def validate_web_bundle_tree(base_dir, manifest_obj):
    base = pathlib.Path(base_dir)
    ui_items = manifest_obj.get("contributes", {}).get("ui", [])
    for item in ui_items:
        bundle = item.get("web_bundle")
        if not bundle:
            continue
        tier = bundle["tier"]
        page_id = item["id"]
        bundle_dir = base / "web" / tier / page_id
        if not bundle_dir.is_dir():
            raise ValueError(f"缺少前端资源目录：{bundle_dir}")
        real_files = {}
        for p in sorted(bundle_dir.rglob("*")):
            if p.is_symlink():
                raise ValueError(f"web_bundle 不允许软链接：{p}")
            if is_junk_name(p.name):
                raise ValueError(f"web_bundle 包含多余文件：{p}")
            if p.is_file():
                rel = p.relative_to(bundle_dir).as_posix()
                data = p.read_bytes()
                real_files[rel] = {"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        expected = [real_files[k] for k in sorted(real_files)]
        if bundle.get("files") != expected:
            raise ValueError(f"web_bundle.files 与磁盘文件摘要/大小不一致：{page_id}")
        entry = bundle.get("entry")
        if entry not in real_files:
            raise ValueError(f"web_bundle 入口文件缺失：{entry}")


def _tar_add_bytes(tf, arcname, data, mode):
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    tf.addfile(info, io.BytesIO(data))


def _tar_add_dir(tf, arcname, mode=0o755):
    info = tarfile.TarInfo(name=arcname)
    info.type = tarfile.DIRTYPE
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    tf.addfile(info)


def archive_rel_path(ext_id, version):
    return f"packages/{ext_id}/{version}/{ext_id}-{version}.tar.gz"


def git_path_exists_in_history(root, rel_path):
    root = pathlib.Path(root).resolve()
    if not (root / ".git").exists():
        return False
    res = subprocess.run(
        ["git", "-C", str(root), "rev-list", "--all", "--max-count=1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return False
    hist = subprocess.run(
        ["git", "-C", str(root), "log", "--all", "--format=%H", "-n", "1", "--", rel_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return hist.returncode == 0 and bool(hist.stdout.strip())


def build_archive(root, raw_manifest):
    root = pathlib.Path(root).resolve()
    ext_id = raw_manifest["id"]
    version = raw_manifest["version"]
    if not MANIFEST_ID_RE.fullmatch(ext_id):
        raise ValueError(f"非法扩展 ID：{ext_id!r}")
    parse_version(version)

    rel_arc = archive_rel_path(ext_id, version)
    arc_path = root / rel_arc
    if arc_path.exists() or git_path_exists_in_history(root, rel_arc):
        raise RuntimeError(
            f"拒绝覆盖已存在的不可变归档：{rel_arc}。请递增版本号后再发布。"
        )

    mod = load_build_module(root)
    packed_obj = mod.packaged_manifest(raw_manifest)
    packed_bytes = (json.dumps(packed_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    # 收集包内文件，确保确定性排序、零缓存垃圾、正确权限
    entries = []  # [(arc_rel_inside_id, bytes, mode)]
    entries.append(("persona-extension.json", packed_bytes, 0o644))
    entries.append(("persona-plugin.json", packed_bytes, 0o644))

    for top in ("bin", "src", "web"):
        top_dir = root / top
        if not top_dir.is_dir():
            raise RuntimeError(f"缺少必选目录：{top}/")
        for p in sorted(top_dir.rglob("*")):
            if any(is_junk_name(part) or part.startswith(".") for part in p.relative_to(root).parts):
                continue
            if p.is_symlink():
                raise RuntimeError(f"打包内容不允许软链接：{p.relative_to(root)}")
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                mode = 0o755 if top == "bin" else 0o644
                entries.append((rel, p.read_bytes(), mode))

    for doc in ("README.md", "LICENSE"):
        doc_path = root / doc
        if doc_path.is_file():
            entries.append((doc, doc_path.read_bytes(), 0o644))

    entries.sort(key=lambda item: item[0])
    dirs = {ext_id}
    for rel, _, _ in entries:
        cur = posixpath.dirname(f"{ext_id}/{rel}")
        while cur:
            dirs.add(cur)
            cur = posixpath.dirname(cur)

    arc_path.parent.mkdir(parents=True, exist_ok=True)
    with open(arc_path, "wb") as raw_f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
                for d in sorted(dirs):
                    _tar_add_dir(tf, d)
                for rel, data, mode in entries:
                    _tar_add_bytes(tf, f"{ext_id}/{rel}", data, mode)

    size = arc_path.stat().st_size
    if size <= 0 or size > PACKAGE_MAX_BYTES:
        raise RuntimeError(f"归档体积异常：{size} bytes")
    digest = sha256_file(arc_path)
    return rel_arc, arc_path, digest, size, packed_obj


def unpack_tar_gz(archive_path, dest_dir):
    dest = pathlib.Path(dest_dir).resolve()
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            name = member.name.lstrip("./") if member.name.startswith("./") else member.name
            if not name or name.startswith("/") or ".." in pathlib.PurePosixPath(name).parts:
                raise ValueError(f"归档包含非法路径：{member.name!r}")
            if member.issym() or member.islnk():
                raise ValueError(f"归档不允许链接条目：{member.name!r}")
            target = (dest / name).resolve()
            try:
                target.relative_to(dest)
            except ValueError:
                raise ValueError(f"归档路径逃逸目标目录：{member.name!r}") from None
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise ValueError(f"无法读取归档文件：{member.name!r}")
                target.write_bytes(src.read())
                os.chmod(target, member.mode & 0o777)
            else:
                raise ValueError(f"归档包含不支持的条目类型：{member.name!r}")


def _verify_single_release_archive(root, cat_manifest, packages):
    if not isinstance(cat_manifest, dict):
        raise ValueError("release 缺少 manifest")
    for forbidden_key in ("tags", "icon"):
        if forbidden_key in cat_manifest:
            raise ValueError(f"索引 manifest 不应包含源码专用字段 {forbidden_key!r}")
    ext_id = cat_manifest.get("id")
    version = cat_manifest.get("version")
    if not isinstance(ext_id, str) or not MANIFEST_ID_RE.fullmatch(ext_id):
        raise ValueError(f"非法扩展 ID：{ext_id!r}")
    parse_version(version)

    if not isinstance(packages, list) or not packages:
        raise ValueError(f"版本 {version} 缺少 packages")
    pkg = packages[0]
    rel_url = pkg.get("url")
    if not isinstance(rel_url, str) or posixpath.normpath("/" + rel_url).lstrip("/") != rel_url:
        raise ValueError(f"非规范相对路径：{rel_url!r}")
    expected_url = archive_rel_path(ext_id, version)
    if rel_url != expected_url:
        raise ValueError(f"归档路径应为 {expected_url!r}，实际为 {rel_url!r}")

    arc_path = root / rel_url
    if not arc_path.is_file():
        raise ValueError(f"索引引用的归档文件不存在：{rel_url}")
    actual_size = arc_path.stat().st_size
    actual_sha = sha256_file(arc_path)
    if pkg.get("size") != actual_size:
        raise ValueError(f"归档 size 不一致：索引={pkg.get('size')}，实际={actual_size}")
    if pkg.get("sha256") != actual_sha:
        raise ValueError(f"归档 sha256 不一致：索引={pkg.get('sha256')}，实际={actual_sha}")

    with tempfile.TemporaryDirectory(prefix="group-radar-verify-") as tmp:
        tmp_path = pathlib.Path(tmp)
        unpack_tar_gz(arc_path, tmp_path)
        top_entries = sorted(p.name for p in tmp_path.iterdir())
        if top_entries != [ext_id]:
            raise ValueError(f"归档顶层目录必须仅为 [{ext_id!r}]，实际为 {top_entries!r}")
        pkg_root = tmp_path / ext_id
        ext_m_raw = (pkg_root / "persona-extension.json").read_bytes()
        plg_m_raw = (pkg_root / "persona-plugin.json").read_bytes()
        if ext_m_raw != plg_m_raw:
            raise ValueError(f"包内 persona-extension.json 与 persona-plugin.json 内容不一致（{version}）")
        pkg_manifest = loads_strict(ext_m_raw)
        for forbidden_key in ("tags", "icon"):
            if forbidden_key in pkg_manifest:
                raise ValueError(f"包内清单不应包含 {forbidden_key!r}")
        if pkg_manifest != cat_manifest:
            raise ValueError(f"包内 persona-extension.json 与市场索引 manifest 不一致（{version}）")
        cmd_rel = pkg_manifest["runtime"]["command"]
        cmd_path = pkg_root / cmd_rel
        if not cmd_path.is_file() or not (cmd_path.stat().st_mode & 0o111):
            raise ValueError(f"包内入口程序不存在或不可执行：{cmd_rel}")
        validate_web_bundle_tree(pkg_root, pkg_manifest)
        for p in pkg_root.rglob("*"):
            if is_junk_name(p.name):
                raise ValueError(f"包内发现多余缓存/垃圾文件：{p.relative_to(pkg_root)}")
        sanitizer = Sanitizer(root)
        sanitizer.scan_directory(pkg_root, prefix=f"archive:{rel_url}::", is_archive=True)
        if sanitizer.findings:
            details = "\n".join(f"  - {loc}: {rule}" for loc, rule in sanitizer.findings[:20])
            raise RuntimeError(f"归档解包内容脱敏检查未通过（{len(sanitizer.findings)} 处）：\n{details}")

    return {"version": version, "url": rel_url, "sha256": actual_sha, "size": actual_size}


def verify_archive_and_index(
    root,
    index_obj=None,
    source_manifest=None,
    *,
    expected_public_keys=None,
    require_signed=False,
):
    root = pathlib.Path(root).resolve()
    sig_meta = {"signed": False, "signatures": [], "verified_key": None, "verified_key_id": None}
    if index_obj is None:
        index_obj, _, sig_meta = verify_catalog_envelope(
            root,
            expected_public_keys=expected_public_keys,
            require_signed=require_signed,
        )
        if index_obj is None:
            raise ValueError("缺少 persona-extensions.json")
    if source_manifest is None:
        source_manifest = loads_strict((root / "persona-extension.json").read_bytes())

    if index_obj.get("market_version") != MARKET_VERSION:
        raise ValueError("persona-extensions.json: market_version 必须为 1")
    name = str(index_obj.get("name") or "").strip()
    if not name or len(name) > MARKET_NAME_MAX_LEN:
        raise ValueError(f"市场名称长度须在 1..{MARKET_NAME_MAX_LEN} 之间")
    homepage = index_obj.get("homepage") or ""
    if homepage and not homepage.startswith("https://"):
        raise ValueError("市场 homepage 必须为 https URL")

    extensions = index_obj.get("extensions")
    if not isinstance(extensions, list) or len(extensions) != 1:
        raise ValueError("persona-extensions.json 必须包含 1 个 extensions 条目")
    entry = extensions[0]
    cat_manifest = entry.get("manifest")
    if not isinstance(cat_manifest, dict):
        raise ValueError("catalog entry 缺少 manifest")

    mod = load_build_module(root)
    expected_packaged = mod.packaged_manifest(source_manifest)
    if cat_manifest != expected_packaged:
        raise ValueError("catalog entry.manifest 与源码清单剥离后不一致")

    tags = entry.get("tags") or []
    validate_tags(tags)
    if tags != (source_manifest.get("tags") or []):
        raise ValueError("catalog entry.tags 与源码清单 tags 不一致")

    top_result = _verify_single_release_archive(root, cat_manifest, entry.get("packages"))

    # 校验历史版本条目（若存在 releases）
    releases = entry.get("releases")
    historical_versions = []
    if releases is not None:
        if not isinstance(releases, list) or not (1 <= len(releases) <= MAX_RELEASES):
            raise ValueError(f"catalog entry.releases 必须是长度 1..{MAX_RELEASES} 的列表")
        seen_versions = {cat_manifest["version"]}
        for rel in releases:
            if not isinstance(rel, dict) or not set(rel.keys()).issubset(RELEASE_FIELDS):
                raise ValueError("releases 条目包含不支持的字段")
            rel_manifest = rel.get("manifest")
            if not isinstance(rel_manifest, dict) or rel_manifest.get("id") != cat_manifest["id"]:
                raise ValueError("releases 条目 manifest.id 与顶层不一致")
            rel_ver = rel_manifest.get("version")
            parse_version(rel_ver)
            if rel_ver in seen_versions:
                raise ValueError(f"releases 包含重复版本：{rel_ver}")
            if compare_versions(rel_ver, cat_manifest["version"]) >= 0:
                raise ValueError(f"历史 releases 版本 {rel_ver} 必须早于当前顶层版本 {cat_manifest['version']}")
            seen_versions.add(rel_ver)
            _verify_single_release_archive(root, rel_manifest, rel.get("packages"))
            historical_versions.append(rel_ver)

    top_result["signed"] = sig_meta["signed"]
    top_result["key_id"] = sig_meta["verified_key_id"]
    top_result["historical_versions"] = historical_versions
    return top_result


def check_historical_archives_immutable(root, base_ref):
    if not base_ref:
        return
    root = pathlib.Path(root).resolve()
    res = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-status", base_ref, "--", "packages"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        status = line.split("\t", 1)[0]
        path_str = line.split("\t", 1)[1]
        if not status.startswith("A"):
            raise RuntimeError(f"禁止修改或删除已发布的历史归档（{status}）：{path_str}")


def _collect_historical_releases(prev_index_obj, new_version):
    if not prev_index_obj or not prev_index_obj.get("extensions"):
        return []
    prev_entry = prev_index_obj["extensions"][0]
    candidates = []
    if isinstance(prev_entry.get("manifest"), dict) and isinstance(prev_entry.get("packages"), list):
        item = {"manifest": prev_entry["manifest"], "packages": prev_entry["packages"]}
        if "l10n" in prev_entry:
            item["l10n"] = prev_entry["l10n"]
        candidates.append(item)
    for rel in prev_entry.get("releases") or []:
        if isinstance(rel, dict) and isinstance(rel.get("manifest"), dict) and isinstance(rel.get("packages"), list):
            item = {"manifest": rel["manifest"], "packages": rel["packages"]}
            if "l10n" in rel:
                item["l10n"] = rel["l10n"]
            candidates.append(item)

    dedup = {}
    for item in candidates:
        ver = item["manifest"].get("version")
        if not ver or ver == new_version or ver in dedup:
            continue
        if compare_versions(ver, new_version) < 0:
            dedup[ver] = item

    from functools import cmp_to_key
    ordered_versions = sorted(dedup.keys(), key=cmp_to_key(compare_versions), reverse=True)[:MAX_RELEASES]
    return [dedup[v] for v in ordered_versions]


def write_market_index(
    root,
    source_manifest,
    packed_manifest,
    rel_arc,
    digest,
    size,
    *,
    prev_index_obj=None,
    sign_keys=None,
):
    tags = source_manifest.get("tags") or []
    validate_tags(tags)
    entry = {
        "manifest": packed_manifest,
        "tags": tags,
        "packages": [
            {
                "url": rel_arc,
                "sha256": digest,
                "size": size,
            }
        ],
    }
    releases = _collect_historical_releases(prev_index_obj, packed_manifest["version"])
    if releases:
        entry["releases"] = releases

    index_obj = {
        "market_version": MARKET_VERSION,
        "name": MARKET_NAME,
        "description": MARKET_DESCRIPTION,
        "homepage": MARKET_HOMEPAGE,
        "extensions": [entry],
    }
    payload_bytes = (json.dumps(index_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    index_path = pathlib.Path(root) / "persona-extensions.json"

    if sign_keys:
        envelope, pub_keys = sign_catalog_payload(payload_bytes, sign_keys)
        out_bytes = (json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        _write_file_atomic(index_path, out_bytes, mode=0o644)
        return index_obj, pub_keys

    _write_file_atomic(index_path, payload_bytes, mode=0o644)
    return index_obj, None


def run_unit_tests(root):
    root = pathlib.Path(root).resolve()
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    res = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"单元测试未通过：\n{res.stdout}\n{res.stderr}")
    lines = [ln.strip() for ln in (res.stderr or res.stdout).splitlines() if ln.strip()]
    return " | ".join(lines[-2:]) if len(lines) >= 2 else (lines[-1] if lines else "OK")


def run_sanitization(root, *, base=None, tip="HEAD", initial=False):
    s = Sanitizer(root)
    s.scan_directory(root, skip_dirs=SKIP_WORKTREE_DIRS, is_archive=False)
    s.scan_git(base=base, tip=tip, initial=initial)
    if s.findings:
        lines = [f"双脱敏门禁拦截：发现 {len(s.findings)} 处敏感信息（明文已脱敏隐藏）"]
        for loc, rule in s.findings[:30]:
            lines.append(f"  - {loc}: {rule}")
        if len(s.findings) > 30:
            lines.append(f"  - （另有 {len(s.findings) - 30} 处未展开）")
        raise RuntimeError("\n".join(lines))
    return {
        "hits": 0,
        "worktree_files": s.worktree_files,
        "archives_scanned": s.archives_scanned,
        "archive_files": s.archive_files,
        "commits_scanned": s.commits_scanned,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parent.parent), help="仓库根目录")
    parser.add_argument("--version", help="指定新版本号（如 0.5.1-beta.1），同步写入 scripts/build.py")
    parser.add_argument(
        "--sign-key",
        action="append",
        dest="sign_keys",
        help=f"Ed25519 私钥 PEM 路径（可重复传参以支持密钥轮换；未传时读取环境变量 {SIGN_KEY_ENV}）",
    )
    parser.add_argument(
        "--public-key",
        action="append",
        dest="public_keys",
        help=f"期望验签的公钥 ed25519:<base64>（可重复；未传时读取 {PUBLIC_KEY_ENV}、README.md 或默认配置公钥）",
    )
    parser.add_argument("--require-signed", action="store_true", help="强制要求 persona-extensions.json 为已签名信封")
    parser.add_argument("--sign-only", action="store_true", help="不改版本号与归档，仅对现有 persona-extensions.json 原内容签名")
    parser.add_argument("--check-only", action="store_true", help="只读检查模式：不写任何文件")
    parser.add_argument("--scan-only", action="store_true", help="仅运行双脱敏扫描与信封/签名/公钥校验")
    parser.add_argument("--base", help="Git 对比基准（PR CI 用）")
    parser.add_argument("--tip", default="HEAD", help="Git 目标提交（默认 HEAD）")
    parser.add_argument("--initial", action="store_true", help="全历史扫描，不指定远端基准")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve()

    if args.scan_only:
        summary = run_sanitization(root, base=args.base, tip=args.tip, initial=args.initial or not args.base)
        _, _, sig_meta = verify_catalog_envelope(
            root,
            expected_public_keys=args.public_keys,
            require_signed=args.require_signed,
        )
        sig_status = f"signed(key_id={sig_meta['verified_key_id']})" if sig_meta["signed"] else "unsigned"
        print(
            "Sanitization PASS: 0 hits | worktree_files=%(worktree_files)d "
            "archives=%(archives_scanned)d archive_files=%(archive_files)d commits=%(commits_scanned)d "
            "| catalog=%(sig_status)s"
            % {**summary, "sig_status": sig_status}
        )
        return 0

    if args.sign_only:
        sign_keys = _resolve_sign_keys(args.sign_keys, root)
        if not sign_keys:
            raise RuntimeError(f"--sign-only 必须通过 --sign-key 或环境变量 {SIGN_KEY_ENV} 提供私钥")
        index_path = root / "persona-extensions.json"
        if not index_path.is_file():
            raise RuntimeError("缺少 persona-extensions.json")
        _, payload_bytes, _ = unwrap_catalog_bytes(index_path.read_bytes())
        envelope, pub_keys = sign_catalog_payload(payload_bytes, sign_keys)
        out_bytes = (json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        _write_file_atomic(index_path, out_bytes, mode=0o644)
        verified = verify_archive_and_index(root, expected_public_keys=pub_keys, require_signed=True)
        print(
            f"Sign-only PASS: version={verified['version']} key_id={verified['key_id']} "
            f"signatures={len(envelope['signatures'])}"
        )
        return 0

    if args.check_only:
        # 1. 双脱敏扫描（含归档解包 + Git 历史）
        scan = run_sanitization(root, base=args.base, tip=args.tip, initial=args.initial or not args.base)
        print(
            "1/4 Sanitization PASS: 0 hits | worktree=%(worktree_files)d archives=%(archives_scanned)d "
            "archive_files=%(archive_files)d commits=%(commits_scanned)d" % scan
        )
        # 2. 历史归档不可变校验
        if args.base:
            check_historical_archives_immutable(root, args.base)
        # 3. 源码清单、web_bundle、信封验签、市场索引与归档一致性校验
        mod = load_build_module(root)
        actual_source = loads_strict((root / "persona-extension.json").read_bytes())
        expected_source = mod.manifest()
        if actual_source != expected_source:
            raise RuntimeError("persona-extension.json 与 scripts/build.py 生成结果不一致，请先运行 python3 scripts/build.py")
        validate_web_bundle_tree(root, actual_source)
        verified = verify_archive_and_index(
            root,
            source_manifest=actual_source,
            expected_public_keys=args.public_keys,
            require_signed=args.require_signed,
        )
        sig_desc = f"signed(key_id={verified['key_id']})" if verified["signed"] else "unsigned"
        print(
            "2/4 Manifest & Index PASS: version=%(version)s url=%(url)s size=%(size)d sha256=%(sha256)s "
            "signature=%(sig_desc)s releases=%(releases)d"
            % {**verified, "sig_desc": sig_desc, "releases": len(verified["historical_versions"])}
        )
        # 4. 全量单测
        ut = run_unit_tests(root)
        print(f"3/4 Unit Tests PASS: {ut}")
        print("4/4 Release check PASS")
        return 0

    # 正式发版流程
    sign_keys = _resolve_sign_keys(args.sign_keys, root)
    if args.require_signed and not sign_keys:
        raise RuntimeError(f"已指定 --require-signed，但未通过 --sign-key 或 {SIGN_KEY_ENV} 提供签名密钥")

    # 若已有市场索引（兼容明文与签名信封），读取历史版本与归档信息
    existing_index_path = root / "persona-extensions.json"
    prev_index_obj = None
    prev_version = None
    if existing_index_path.is_file():
        prev_index_obj, _, _ = unwrap_catalog_bytes(existing_index_path.read_bytes())
        if prev_index_obj.get("extensions"):
            prev_version = prev_index_obj["extensions"][0]["manifest"]["version"]

    source_manifest = sync_source_manifest(root, version=args.version)
    new_version = source_manifest["version"]
    parse_version(new_version)
    if prev_version and compare_versions(new_version, prev_version) <= 0:
        raise RuntimeError(f"新版本 {new_version} 必须严格大于当前已发布版本 {prev_version}")
    validate_web_bundle_tree(root, source_manifest)

    # ① 双脱敏门禁（打包前）
    scan_pre = run_sanitization(root, base=args.base, tip=args.tip, initial=args.initial or not args.base)
    print(
        "1/5 Pre-pack Sanitization PASS: 0 hits | worktree=%(worktree_files)d commits=%(commits_scanned)d"
        % scan_pre
    )

    # ② 全量单测
    ut = run_unit_tests(root)
    print(f"2/5 Unit Tests PASS: {ut}")

    # ③ 打包不可变归档
    rel_arc, _, digest, size, packed_manifest = build_archive(root, source_manifest)
    print(f"3/5 Archive Built: {rel_arc} ({size} bytes, sha256={digest})")

    # ④ 写入并（按需）签名 persona-extensions.json，再完成信封验签、解包与包内脱敏复扫
    _, signed_pub_keys = write_market_index(
        root,
        source_manifest,
        packed_manifest,
        rel_arc,
        digest,
        size,
        prev_index_obj=prev_index_obj,
        sign_keys=sign_keys,
    )
    verify_pub_keys = args.public_keys or signed_pub_keys
    verified = verify_archive_and_index(
        root,
        source_manifest=source_manifest,
        expected_public_keys=verify_pub_keys,
        require_signed=bool(sign_keys) or args.require_signed,
    )
    sig_desc = f"signed(key_id={verified['key_id']})" if verified["signed"] else "unsigned"
    print(
        f"4/5 Index Verified: version={verified['version']} url={verified['url']} "
        f"signature={sig_desc} historical_releases={len(verified['historical_versions'])}"
    )

    # ⑤ 最终全仓 + 全归档双脱敏复扫
    scan_post = run_sanitization(root, base=args.base, tip=args.tip, initial=args.initial or not args.base)
    print(
        "5/5 Post-pack Sanitization PASS: 0 hits | worktree=%(worktree_files)d "
        "archives=%(archives_scanned)d archive_files=%(archive_files)d commits=%(commits_scanned)d"
        % scan_post
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
