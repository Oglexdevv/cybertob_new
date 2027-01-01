# 🧠 ACCOUNT LOCKOUT
#
# Separate from the per-IP rate limit on /login (which stops one IP from
# hammering the endpoint). This stops repeated wrong-password attempts
# against ONE ACCOUNT, even if the attacker spreads their guesses across
# many different IP addresses / a botnet — a per-IP limit alone can't
# catch that pattern.
#
# Why the IP dimension exists
# ---------------------------
# A plain "lock the username after 8 failures" rule lets anyone who knows
# an account name lock the real owner out for 15 minutes by sending eight
# wrong passwords. Failures are therefore counted per (username, IP): the
# attacker locks only their own source. A much higher account-wide ceiling
# (LOGIN_LOCKOUT_ACCOUNT_THRESHOLD, default 50) still stops a distributed
# botnet without making casual denial-of-service easy.

from datetime import datetime, timedelta, timezone

from backend.core.config import (
    LOGIN_LOCKOUT_ACCOUNT_THRESHOLD,
    LOGIN_LOCKOUT_MINUTES,
    LOGIN_LOCKOUT_THRESHOLD,
)
from backend.core.db import get_connection
from backend.core.audit import audit_account_lock

# Sentinel row that accumulates every failure for an account, regardless
# of source IP. It is never a real client address.
_GLOBAL_IP = "*"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_row_locked(conn, username: str, ip: str) -> bool:
    cursor = conn.execute(
        "SELECT locked_until FROM login_attempts WHERE username = ? AND ip = ?",
        (username, ip),
    )
    row = cursor.fetchone()
    if not row or not row[0]:
        return False
    try:
        locked_until = datetime.fromisoformat(row[0])
    except (TypeError, ValueError):
        return False
    return _now() < locked_until


def is_locked_out(username: str, ip: str = "") -> bool:
    """True if this account is locked for this IP or account-wide."""
    conn = get_connection()
    try:
        return _is_row_locked(conn, username, ip) or _is_row_locked(
            conn, username, _GLOBAL_IP
        )
    finally:
        conn.close()


def _bump(
    conn,
    username: str,
    ip: str,
    threshold: int,
    minutes: int,
) -> tuple[int, bool]:
    """Increment one counter row and lock it when it crosses the limit."""
    row = conn.execute(
        "SELECT failed_count FROM login_attempts WHERE username = ? AND ip = ?",
        (username, ip),
    ).fetchone()

    new_count = (row[0] + 1) if row else 1
    locked_until = None
    if new_count >= threshold:
        locked_until = (_now() + timedelta(minutes=minutes)).isoformat()

    if row:
        conn.execute(
            "UPDATE login_attempts SET failed_count = ?, locked_until = ? "
            "WHERE username = ? AND ip = ?",
            (new_count, locked_until, username, ip),
        )
    else:
        conn.execute(
            "INSERT INTO login_attempts (username, ip, failed_count, locked_until) "
            "VALUES (?, ?, ?, ?)",
            (username, ip, new_count, locked_until),
        )

    return new_count, bool(locked_until)


def record_failed_attempt(username: str, ip: str = "") -> tuple[int, bool]:
    """
    Record a failed login attempt.

    Returns:
        tuple: (new_failed_count_for_this_source, was_locked)
    """
    conn = get_connection()
    try:
        pair_count, pair_locked = _bump(
            conn,
            username,
            ip,
            LOGIN_LOCKOUT_THRESHOLD,
            LOGIN_LOCKOUT_MINUTES,
        )
        global_count, global_locked = _bump(
            conn,
            username,
            _GLOBAL_IP,
            LOGIN_LOCKOUT_ACCOUNT_THRESHOLD,
            LOGIN_LOCKOUT_MINUTES,
        )
        conn.commit()
    finally:
        conn.close()

    if pair_locked or global_locked:
        # The IP is already available at the route; passing it here makes
        # the audit row useful without ever logging the password.
        audit_account_lock(
            username,
            ip=ip or "unknown",
            failed_attempts=global_count if global_locked else pair_count,
        )

    return pair_count, pair_locked


def reset_attempts(username: str, ip: str = "") -> None:
    """Called after a successful login — clear this source and the global count."""
    conn = get_connection()
    try:
        conn.execute(
            "DELETE FROM login_attempts WHERE username = ? AND ip IN (?, ?)",
            (username, ip, _GLOBAL_IP),
        )
        conn.commit()
    finally:
        conn.close()
