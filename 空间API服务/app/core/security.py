"""API Key 生成与验证。"""

import hashlib
import secrets


def generate_api_key() -> tuple[str, str]:
    """生成 API Key，返回 (raw_key, key_hash)。"""
    raw = "vcs_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    return raw, key_hash


def verify_api_key(raw_key: str, key_hash: str) -> bool:
    return hashlib.sha256(raw_key.encode()).hexdigest() == key_hash
