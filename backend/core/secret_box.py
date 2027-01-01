# 🧠 SECRET BOX — small at-rest encryption helper
#
# Some values must be recoverable by the server (a TOTP secret is useless
# if it is only hashed). This module encrypts such values with Fernet
# (AES-128-CBC + HMAC-SHA256, authenticated) using a key derived from the
# existing SECRET_KEY via HKDF-SHA256.
#
# Honest limitation: the key lives on the same machine as the database.
# This protects against a copied database/backup that does NOT include
# .env — not against an attacker who already has full disk access. Disk
# encryption (BitLocker) is what covers that case.
#
# Backwards compatibility: values written before this module existed are
# plaintext. decrypt_secret() returns them unchanged, and the next write
# upgrades them to the "enc:v1:" format.

import base64
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from backend.core.config import SECRET_KEY

_PREFIX = "enc:v1:"
_SALT = b"cybertob-secret-box-v1"


def _derive_key(info: bytes) -> bytes:
    """Derive a 32-byte key from SECRET_KEY for one specific purpose."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        info=info,
    )
    return hkdf.derive((SECRET_KEY or "").encode("utf-8"))


@lru_cache(maxsize=8)
def _fernet(info: bytes) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_derive_key(info)))


def encrypt_secret(plaintext: str, purpose: str = "totp") -> str:
    """Encrypt a value for storage. Output is safe to put in a TEXT column."""
    if plaintext is None:
        return ""
    token = _fernet(purpose.encode("utf-8")).encrypt(plaintext.encode("utf-8"))
    return _PREFIX + token.decode("ascii")


def decrypt_secret(value: str, purpose: str = "totp") -> str:
    """Decrypt a stored value. Legacy plaintext is returned unchanged."""
    if not value:
        return ""
    if not value.startswith(_PREFIX):
        return value
    try:
        token = value[len(_PREFIX):].encode("ascii")
        return _fernet(purpose.encode("utf-8")).decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError):
        # Wrong key or corrupted value: behave as "no secret" rather than
        # crashing login/2FA for the user.
        return ""


def is_encrypted(value: str) -> bool:
    return bool(value) and value.startswith(_PREFIX)


# ── Keyed hashing for single-use codes ──────────────────────────────────
#
# Backup codes used to be stored as a bare SHA-256. A bare hash of an
# 8-character code from a 32-symbol alphabet can be brute-forced offline
# in minutes if someone steals the database, which defeats the point of
# 2FA. Keying the hash with SECRET_KEY (HMAC-SHA256) means the database
# alone is not enough to recover or test codes.

def hmac_secret(secret: str, purpose: str = "api-keys") -> str:
    """Keyed hash for a high-entropy secret (HMAC-SHA256, hex).

    Unlike ``hmac_code`` this preserves case and whitespace: API keys are
    random URL-safe strings, so normalising them would silently accept a
    different key that differs only by letter case. The purpose string is
    domain separation, so an API-key hash can never be used as a backup
    code (or the reverse).
    """
    import hashlib
    import hmac as _hmac

    key = _derive_key(purpose.encode("utf-8"))
    return _hmac.new(
        key, (secret or "").encode("utf-8"), hashlib.sha256
    ).hexdigest()


def hmac_code(code: str, purpose: str = "backup-codes") -> str:
    """Keyed hash for a single-use code (HMAC-SHA256, hex).

    The default purpose keeps every existing backup-code hash valid.
    Invite codes pass their own purpose so a hash from one feature can
    never be replayed as a hash from the other.
    """
    import hashlib
    import hmac as _hmac

    key = _derive_key(purpose.encode("utf-8"))
    return _hmac.new(key, (code or "").strip().upper().encode("utf-8"), hashlib.sha256).hexdigest()


def legacy_sha256(code: str) -> str:
    """Old unkeyed hash, kept only to recognise pre-existing values."""
    import hashlib

    return hashlib.sha256((code or "").encode("utf-8")).hexdigest()


def code_matches(code: str, stored_hash: str) -> bool:
    """Constant-time check against a keyed hash, falling back to legacy SHA-256."""
    import hmac as _hmac

    if not stored_hash:
        return False
    stored_hash = stored_hash.strip()
    if _hmac.compare_digest(hmac_code(code), stored_hash):
        return True
    return _hmac.compare_digest(legacy_sha256(code), stored_hash)
