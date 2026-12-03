"""
Authenticated symmetric encryption at rest (Fernet: AES-128-CBC + HMAC-SHA256)
and identifier masking utilities for confidential G-10 PII (National IDs & Next of Kin).
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import models

ENC_PREFIX = "enc:v1:"


def _derive_fernet_key() -> bytes:
    """Derive a 32-byte url-safe base64 Fernet key from `G10_DATA_ENCRYPTION_KEY` or `SECRET_KEY`."""
    raw_secret = getattr(settings, "G10_DATA_ENCRYPTION_KEY", "") or settings.SECRET_KEY
    digest = hashlib.sha256(f"g10-pii-key-v1:{raw_secret}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_sensitive_text(plaintext: str | None) -> str:
    """Encrypt non-empty plaintext using authenticated Fernet (`enc:v1:...`)."""
    if not plaintext:
        return ""
    if plaintext.startswith(ENC_PREFIX):
        return plaintext
    token = Fernet(_derive_fernet_key()).encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_sensitive_text(stored: str | None) -> str:
    """Decrypt a Fernet-encrypted string (`enc:v1:...`), cleanly passing through legacy plaintext."""
    if not stored:
        return ""
    if not stored.startswith(ENC_PREFIX):
        return stored
    raw_token = stored[len(ENC_PREFIX) :].encode("ascii")
    try:
        return Fernet(_derive_fernet_key()).decrypt(raw_token).decode("utf-8")
    except InvalidToken:
        return ""


def mask_identifier(value: str | None, visible_tail: int = 4) -> str:
    """Mask sensitive ID/Passport numbers keeping only the last `visible_tail` characters."""
    cleaned = (value or "").strip()
    if not cleaned:
        return "—"
    if len(cleaned) <= visible_tail:
        return "•" * len(cleaned)
    return ("•" * (len(cleaned) - visible_tail)) + cleaned[-visible_tail:]


class EncryptedTextField(models.TextField):
    """
    Transparent Fernet-encrypted `TextField` protecting confidential Next of Kin fields at rest.

    Stored in SQLite/PostgreSQL/MySQL strictly as `enc:v1:<fernet-ciphertext>`, while presenting
    ordinary Python `str` values to Django models, forms, and templates.
    """

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value is None or value == "":
            return "" if not self.null else None
        return encrypt_sensitive_text(str(value))

    def from_db_value(self, value, expression, connection):
        if value is None or value == "":
            return value
        return decrypt_sensitive_text(str(value))

    def to_python(self, value):
        if value is None or value == "":
            return value
        s = str(value)
        if s.startswith(ENC_PREFIX):
            return decrypt_sensitive_text(s)
        return s

