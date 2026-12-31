"""Fernet encryption helpers for storing per-company integration tokens safely in MongoDB."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("onboardbuddy.crypto")

_DEV_FALLBACK_KEY: bytes | None = None


def _get_fernet() -> Fernet:
    global _DEV_FALLBACK_KEY
    raw_key = (os.getenv("INTEGRATION_ENCRYPTION_KEY") or "").strip()
    if raw_key:
        try:
            return Fernet(raw_key.encode("utf-8"))
        except Exception:
            # Allow human-friendly passphrase by deriving a valid 32-byte Fernet key
            digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
            return Fernet(base64.urlsafe_b64encode(digest))

    if _DEV_FALLBACK_KEY is None:
        seed = (os.getenv("JWT_SECRET") or "").strip() or "onboardbuddy-local-dev-key"
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        _DEV_FALLBACK_KEY = base64.urlsafe_b64encode(digest)
        if seed == "onboardbuddy-local-dev-key":
            logger.warning(
                "INTEGRATION_ENCRYPTION_KEY not set in .env; using derived local dev key. "
                "Set INTEGRATION_ENCRYPTION_KEY for production security."
            )
    return Fernet(_DEV_FALLBACK_KEY)


def encrypt_dict(data: dict[str, Any]) -> str:
    payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return _get_fernet().encrypt(payload).decode("utf-8")


def decrypt_dict(token: str) -> dict[str, Any]:
    try:
        raw = _get_fernet().decrypt(token.encode("utf-8"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (InvalidToken, ValueError, TypeError) as exc:
        logger.warning("Failed to decrypt stored integration config: %s", exc)
        return {}


def mask_secret(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) <= 6:
        return "***"
    return f"{text[:3]}...{text[-3:]}"
