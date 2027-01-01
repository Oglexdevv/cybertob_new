# 🧠 PASSWORD HASHING (bcrypt, no passlib)
#
# Why this module exists instead of importing bcrypt in every route:
#
# passlib was abandoned upstream and its bcrypt backend breaks with modern
# bcrypt releases (it reads `bcrypt.__about__`, which was removed, and it
# also has no idea that bcrypt 5 raises on passwords longer than 72
# bytes). Keeping one small wrapper means the 72-byte rule is applied in
# exactly one place and can never drift between signup, login and
# password change.
#
# Compatibility: passlib produced standard `$2b$` bcrypt hashes, and
# bcrypt.checkpw reads those unchanged. Existing accounts keep working
# without a reset.

import bcrypt

# bcrypt only uses the first 72 bytes of a password. Modern bcrypt
# releases raise ValueError instead of silently truncating, so we
# truncate deliberately and consistently: a 100-character passphrase is
# still hashed as its first 72 bytes at both signup and login.
BCRYPT_MAX_BYTES = 72


def _prepare(password: str) -> bytes:
    """Encode and cap a password to the bytes bcrypt will actually use."""
    return (password or "").encode("utf-8")[:BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    """Hash a password for storage (bcrypt, cost factor 12)."""
    return bcrypt.hashpw(_prepare(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """Constant-time check of a password against a stored bcrypt hash.

    Returns False (never raises) for missing, malformed or non-bcrypt
    values, so a corrupted row cannot crash login.
    """
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(_prepare(password), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False
