# 🧠 ONE-TIME INVITE CODES
#
# A shared invite code can be forwarded to anyone, and once it leaks it
# keeps working. These codes are single-use, expiring, revocable, and
# stored only as a keyed HMAC. The plaintext is shown once by
# scripts/create_invite.py and never written to the database or the log.
#
# The HMAC key is derived from SECRET_KEY. Rotating SECRET_KEY therefore
# invalidates unused invites (they can simply be regenerated).

import secrets
from datetime import datetime, timedelta, timezone

from backend.core.audit import AuditEventType, audit_event
from backend.core.config import INVITE_CODE_EXPIRE_DAYS
from backend.core.db import get_connection
from backend.core.secret_box import hmac_code

# 32-character alphabet without O/0/I/1, so a code can be read aloud.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_RAW_LENGTH = 12  # 12 * log2(32) = 60 bits of entropy
_GROUP_SIZE = 4


def normalize_invite_code(code: str) -> str:
    """Uppercase and remove separators so input is forgiving."""
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _hash_code(code: str) -> str:
    normalized = normalize_invite_code(code)
    # Domain-separated from backup codes: the same secret key must not
    # produce interchangeable hashes for two different features.
    return hmac_code(normalized, "invite-codes") if normalized else ""


def _format_code(raw: str) -> str:
    groups = [raw[i:i + _GROUP_SIZE] for i in range(0, len(raw), _GROUP_SIZE)]
    return "CYB-" + "-".join(groups)


def create_invite(
    note: str = "",
    expires_days: int | None = None,
    actor: str | None = None,
) -> str:
    """Create a one-time code and return the plaintext exactly once."""
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(_RAW_LENGTH))
    code = _format_code(raw)
    code_hash = _hash_code(code)

    days = INVITE_CODE_EXPIRE_DAYS if expires_days is None else int(expires_days)
    expires_at = None
    if days > 0:
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=days)
        ).isoformat()

    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO invite_codes (code_hash, expires_at, note) VALUES (?, ?, ?)",
            (code_hash, expires_at, (note or "")[:200]),
        )
        conn.commit()
    finally:
        conn.close()

    audit_event(
        AuditEventType.ADMIN_ACTION,
        username=actor,
        ip=None,
        outcome="success",
        details={
            "action": "invite_created",
            "code_id": code_hash[:8],
            "expires_at": expires_at,
            "note": (note or "")[:200],
        },
        log_level="warning",
    )

    return code


def consume_invite(code: str, username: str) -> bool:
    """
    Atomically mark a code used. Returns False for unknown, expired,
    revoked, or already-used codes. The code itself is never stored.
    """
    code_hash = _hash_code(code)
    if not code_hash:
        return False

    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE invite_codes
            SET used_at = ?, used_by = ?
            WHERE code_hash = ?
              AND used_at IS NULL
              AND revoked = 0
              AND (expires_at IS NULL OR expires_at > ?)
            """,
            (now, username, code_hash, now),
        )
        conn.commit()
        consumed = cursor.rowcount == 1
    finally:
        conn.close()

    if consumed:
        audit_event(
            AuditEventType.ADMIN_ACTION,
            username=username,
            ip=None,
            outcome="success",
            details={"action": "invite_used", "code_id": code_hash[:8]},
            log_level="warning",
        )
    return consumed


def release_invite(code: str, username: str) -> None:
    """Undo a consume when signup fails after the code was claimed."""
    code_hash = _hash_code(code)
    if not code_hash:
        return
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE invite_codes SET used_at = NULL, used_by = NULL "
            "WHERE code_hash = ? AND used_by = ?",
            (code_hash, username),
        )
        conn.commit()
    finally:
        conn.close()


def revoke_invite(code: str) -> bool:
    """Revoke an unused code. Returns False if it is unknown or already used."""
    code_hash = _hash_code(code)
    if not code_hash:
        return False
    conn = get_connection()
    try:
        cursor = conn.execute(
            "UPDATE invite_codes SET revoked = 1 "
            "WHERE code_hash = ? AND used_at IS NULL",
            (code_hash,),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def revoke_invite_by_id(invite_id: str) -> bool:
    """Revoke by the short ID shown in the admin list (a hash prefix).

    The full HMAC is never displayed, so the console cannot revoke by
    plaintext (which it never had). The LIKE pattern needs escaping for
    the rare `%`/`_` characters, so only hex characters are accepted.
    """
    prefix = (invite_id or "").strip().lower()
    if not prefix or len(prefix) < 6 or not all(c in "0123456789abcdef" for c in prefix):
        return False
    conn = get_connection()
    try:
        cursor = conn.execute(
            "UPDATE invite_codes SET revoked = 1 "
            "WHERE code_hash LIKE ? AND used_at IS NULL",
            (prefix + "%",),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def list_invites(limit: int = 50) -> list:
    """Return invite status without exposing the plaintext or full hash."""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT code_hash, created_at, expires_at, used_at, used_by, note, revoked
            FROM invite_codes
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    finally:
        conn.close()

    return [
        {
            "id": row[0][:8],
            "created_at": row[1],
            "expires_at": row[2],
            "used_at": row[3],
            "used_by": row[4],
            "note": row[5],
            "revoked": bool(row[6]),
        }
        for row in rows
    ]
