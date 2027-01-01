# 🧠 PERSONAL API KEYS
#
# A browser session is the normal way to use Cybertob, but a business or a
# script may need to ask questions without a browser. Personal keys solve
# that without sharing a password or a refresh cookie.
#
# Security properties:
# - The plaintext key is returned exactly once. Only a keyed HMAC-SHA256
#   (derived from SECRET_KEY, domain-separated from backup and invite
#   codes) is stored, so a copied database alone cannot mint a working key.
# - A key is account-scoped. Routes decide what a key may call; this module
#   only answers "which account owns this key?".
# - Revocation is immediate and checked on every request.
# - Keys are created under a per-account cap, claimed inside one write
#   transaction so two concurrent creates cannot both take the last slot.
#
# The key format is `cyb_` plus 32 random bytes (URL-safe). The first 12
# characters are safe to display in the account list.

import secrets

from backend.core.config import MAX_API_KEYS_PER_USER
from backend.core.db import get_connection
from backend.core.secret_box import hmac_secret

KEY_PREFIX = "cyb_"
_PREFIX_DISPLAY_LENGTH = 12
_RAW_BYTES = 32
_LABEL_MAX = 60
_HASH_PURPOSE = "api-keys"


def _hash_key(key: str) -> str:
    """Keyed hash of a presented key. Case is significant."""
    return hmac_secret(key or "", _HASH_PURPOSE)


def _new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(_RAW_BYTES)


def _record_from_row(row) -> dict:
    return {
        "id": row[0],
        "prefix": row[1],
        "label": row[2],
        "created_at": row[3],
        "last_used_at": row[4],
        "revoked": bool(row[5]),
        "revoked_at": row[6],
    }


_SELECT_RECORD = """
    SELECT id, prefix, label, created_at, last_used_at, revoked, revoked_at
    FROM api_keys
"""


def create_api_key(username: str, label: str = "", max_active: int | None = None):
    """Create a key and return ``(plaintext, record)``.

    Returns ``None`` when the account already holds the maximum number of
    active keys. The caller must show the plaintext once and then forget it.
    """
    limit = MAX_API_KEYS_PER_USER if max_active is None else int(max_active)
    if limit == 0:
        return None

    key = _new_key()
    digest = _hash_key(key)
    prefix = key[:_PREFIX_DISPLAY_LENGTH]
    clean_label = (label or "").strip()[:_LABEL_MAX]

    conn = get_connection()
    try:
        # One write transaction covers count + insert. Without it, two
        # requests could both read "9 of 10" and create an 11th key.
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT COUNT(*) FROM api_keys WHERE username = ? AND revoked = 0",
            (username,),
        ).fetchone()[0]
        if int(active or 0) >= limit:
            conn.rollback()
            return None

        cursor = conn.execute(
            """
            INSERT INTO api_keys (username, key_hash, prefix, label)
            VALUES (?, ?, ?, ?)
            """,
            (username, digest, prefix, clean_label),
        )
        key_id = cursor.lastrowid
        row = conn.execute(
            _SELECT_RECORD + " WHERE id = ?", (key_id,)
        ).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return key, _record_from_row(row)


def list_api_keys(username: str, limit: int = 100) -> list:
    """Safe metadata for the account screen. Never includes the hash/key."""
    safe_limit = max(1, min(int(limit), 200))
    conn = get_connection()
    try:
        rows = conn.execute(
            _SELECT_RECORD
            + " WHERE username = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (username, safe_limit),
        ).fetchall()
    finally:
        conn.close()
    return [_record_from_row(row) for row in rows]


def revoke_api_key(username: str, key_id: int) -> bool:
    """Revoke one key owned by this account. Already-revoked is not found."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE api_keys
            SET revoked = 1, revoked_at = datetime('now')
            WHERE id = ? AND username = ? AND revoked = 0
            """,
            (int(key_id), username),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def authenticate_api_key(key: str):
    """Return the account that owns a live key, or None.

    The lookup is by keyed hash, so the database never holds a usable
    credential. The account row is joined so a key that outlived its
    account (a crash during deletion) cannot authenticate.
    """
    if not key or not key.startswith(KEY_PREFIX) or len(key) > 200:
        return None

    digest = _hash_key(key)
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT k.id, k.username
            FROM api_keys k
            JOIN users u ON u.username = k.username
            WHERE k.key_hash = ? AND k.revoked = 0
            """,
            (digest,),
        ).fetchone()
        if not row:
            return None

        # Updating on every request would take a write lock for each turn.
        # Minute precision is enough for "last used" and keeps the chat
        # queue from serializing behind this bookkeeping.
        conn.execute(
            """
            UPDATE api_keys
            SET last_used_at = datetime('now')
            WHERE id = ?
              AND (last_used_at IS NULL
                   OR last_used_at < datetime('now', '-60 seconds'))
            """,
            (row[0],),
        )
        conn.commit()
        return row[1]
    finally:
        conn.close()


def count_active_api_keys(username: str) -> int:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM api_keys WHERE username = ? AND revoked = 0",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0] or 0)


def describe_key_for_export(username: str) -> list:
    """Export metadata only; never a hash or plaintext key."""
    return list_api_keys(username, limit=200)
