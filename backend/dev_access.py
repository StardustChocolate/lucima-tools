"""Local verification for restricted operations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets


VERIFIER_FILE = Path(__file__).with_name("dev-access.local.json")
_ITERATIONS = 600_000


def _derive(value: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", value.strip().encode("utf-8"), salt, _ITERATIONS)


def check_dev_pass(value: str | None) -> bool:
    """Reject missing or unreadable configuration."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        record = json.loads(VERIFIER_FILE.read_bytes())
        if not isinstance(record, dict) or record.get("version") != 1:
            return False
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["digest"])
        if len(salt) != 16 or len(expected) != 32:
            return False
        return secrets.compare_digest(_derive(value, salt), expected)
    except (KeyError, OSError, ValueError, TypeError, OverflowError):
        return False


def save_verifier(value: str) -> None:
    if not value.strip():
        raise ValueError("输入不能为空")
    salt = secrets.token_bytes(16)
    record = {"version": 1, "salt": salt.hex(), "digest": _derive(value, salt).hex()}
    temp = VERIFIER_FILE.with_suffix(".json.tmp")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(record, stream)
    temp.replace(VERIFIER_FILE)


if __name__ == "__main__":
    from getpass import getpass

    first = getpass("输入新值（不显示） ").strip()
    if not first or first != getpass("再次输入 ").strip():
        raise SystemExit("输入为空或两次输入不一致，配置未变更。")
    save_verifier(first)
    print("已更新本机配置。安装包需重新构建后生效。")
