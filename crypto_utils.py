"""
Fernet Encryption-at-Rest Helpers for Sensitive User Credentials in FinCompass.

Encrypts sensitive fields (`pan_number`, `imap_app_password`, `pdf_password`,
`cas_pdf_password`, `gemini_api_key`) with an `enc::` prefix before persisting
to Turso/SQLite, while transparently reading legacy plaintext values without
breaking existing accounts.

Key resolution order:
  1. `DATA_ENCRYPTION_KEY` in environment or Streamlit Secrets (recommended for production)
  2. Derived key from `TURSO_AUTH_TOKEN` (consistent across Streamlit Cloud worker restarts)
  3. Deterministic local fallback seed for offline/test environments
"""

import base64
import hashlib
import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken


_ENC_PREFIX = "enc::"
_LOCAL_FALLBACK_SEED = "fincompass-local-dev-fernet-seed-v1"


def _read_secret(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    try:
        import streamlit as st
        s_val = st.secrets.get(name, "")
        if s_val:
            return str(s_val).strip()
    except Exception:
        pass
    return ""


def _derive_fernet_key(secret_material: str) -> bytes:
    """Turn any non-empty string (or valid 44-char Fernet key) into a valid Fernet key."""
    raw = secret_material.encode("utf-8")
    try:
        Fernet(raw)
        return raw
    except Exception:
        digest = hashlib.sha256(raw).digest()
        return base64.urlsafe_b64encode(digest)


def _get_fernet(override_key: Optional[str] = None) -> Fernet:
    if override_key:
        return Fernet(_derive_fernet_key(override_key))
    configured = _read_secret("DATA_ENCRYPTION_KEY")
    if configured:
        return Fernet(_derive_fernet_key(configured))
    turso_tok = _read_secret("TURSO_AUTH_TOKEN")
    if turso_tok:
        return Fernet(_derive_fernet_key(f"fincompass-enc::{turso_tok}"))
    return Fernet(_derive_fernet_key(_LOCAL_FALLBACK_SEED))


def is_encrypted(value: Optional[str]) -> bool:
    return bool(value and str(value).startswith(_ENC_PREFIX))


def encrypt_secret(value: Optional[str], override_key: Optional[str] = None) -> str:
    """Encrypt a sensitive string with `enc::` prefix. Empty values remain empty."""
    s = str(value or "").strip()
    if not s:
        return ""
    if s.startswith(_ENC_PREFIX):
        return s
    token = _get_fernet(override_key).encrypt(s.encode("utf-8")).decode("utf-8")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(value: Optional[str], override_key: Optional[str] = None) -> str:
    """Decrypt an `enc::`-prefixed value; legacy plaintext values pass through unchanged."""
    s = str(value or "").strip()
    if not s:
        return ""
    if not s.startswith(_ENC_PREFIX):
        return s
    token = s[len(_ENC_PREFIX):].encode("utf-8")
    try:
        return _get_fernet(override_key).decrypt(token).decode("utf-8")
    except InvalidToken:
        # Try local fallback key in case DB moved from local dev to cloud
        try:
            return Fernet(_derive_fernet_key(_LOCAL_FALLBACK_SEED)).decrypt(token).decode("utf-8")
        except Exception:
            return ""
    except Exception:
        return ""
