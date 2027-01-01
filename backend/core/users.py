# 🧠 USER ACCOUNTS
#
# Password hashing goes through core/passwords.py (direct bcrypt, no
# passlib). Deletion removes database rows, files on disk and vector memory.
#
# Slice 4 adds a role per account. The role lives in the database, not in
# the access token, so demoting an administrator takes effect on the next
# request instead of waiting for the token to expire.

import os

from backend.core.db import get_connection
from backend.core.security_utils import validate_username, validate_password, is_password_breached
from backend.core.vector_memory import delete_user_data_sync
from backend.core.passwords import hash_password, verify_password
from backend.core.config import UPLOAD_DIR
from backend.core.logger import log

ROLE_USER = "user"
ROLE_ADMIN = "admin"
VALID_ROLES = (ROLE_USER, ROLE_ADMIN)


# 🧠 create user
def create_user(username: str, password: str):
    valid_username, username_error = validate_username(username)
    if not valid_username:
        return False, username_error

    valid_password, password_error = validate_password(password)
    if not valid_password:
        return False, password_error

    if is_password_breached(password):
        return False, (
            "This password has appeared in a known data breach. "
            "Please choose a different password."
        )

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT username FROM users WHERE username = ?", (username,))
    if cursor.fetchone():
        conn.close()
        return False, "User already exists"

    hashed = hash_password(password)
    cursor.execute(
        "INSERT INTO users (username, password, onboarding_seen) "
        "VALUES (?, ?, 0)",
        (username, hashed)
    )

    # The first account owns a fresh install and must be able to administer
    # it. This is one atomic statement: if an admin already exists nothing
    # changes, so a later signup can never promote itself by racing.
    cursor.execute(
        """
        UPDATE users SET role = 'admin'
        WHERE username = ?
          AND NOT EXISTS (SELECT 1 FROM users WHERE role = 'admin')
        """,
        (username,),
    )

    conn.commit()
    conn.close()
    return True, "User created successfully"


# 🧠 verify user
def verify_user(username: str, password: str):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT password FROM users WHERE username = ?",
        (username,)
    )
    row = cursor.fetchone()
    conn.close()
    if not row:
        return False
    return verify_password(password, row[0])


# 🧠 roles
def get_user_role(username: str):
    """Return 'admin'/'user', or None when the account does not exist."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT role FROM users WHERE username = ?", (username,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    role = row[0] or ROLE_USER
    return role if role in VALID_ROLES else ROLE_USER


def set_user_role(username: str, role: str) -> bool:
    """Change an existing account's role. Returns False for unknown users."""
    if role not in VALID_ROLES:
        raise ValueError("Unknown role")
    conn = get_connection()
    try:
        cursor = conn.execute(
            "UPDATE users SET role = ? WHERE username = ?",
            (role, username),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def count_admins() -> int:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin'"
        ).fetchone()
    finally:
        conn.close()
    return int(row[0] or 0)


def get_shared_cache_enabled(username: str) -> bool:
    """Whether this account lets its searches use the shared caches.

    A missing account is treated as opted in, which matches the column
    default; every caller authenticates first, so this only matters for a
    token whose account was deleted mid-request.
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT shared_cache_enabled FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    if not row or row[0] is None:
        return True
    return bool(row[0])


def set_shared_cache_enabled(username: str, enabled: bool) -> bool:
    """Persist the per-account shared-cache preference."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            "UPDATE users SET shared_cache_enabled = ? WHERE username = ?",
            (1 if enabled else 0, username),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def get_onboarding_seen(username: str) -> bool:
    """Whether this account has dismissed the welcome guide.

    A missing account reports True so a token whose account was deleted
    mid-request cannot trigger a welcome card for nobody.
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT onboarding_seen FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    if not row or row[0] is None:
        return True
    return bool(row[0])


def set_onboarding_seen(username: str, seen: bool) -> bool:
    """Remember that the welcome guide was shown and dismissed.

    Stored in the database, not the browser, so the guide follows the
    account to a second device instead of reappearing there.
    """
    conn = get_connection()
    try:
        cursor = conn.execute(
            "UPDATE users SET onboarding_seen = ? WHERE username = ?",
            (1 if seen else 0, username),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def list_accounts(usage_date: str) -> list:
    """Admin overview rows. Never returns hashes, secrets or backup codes."""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT
                u.username,
                u.role,
                u.totp_enabled,
                (SELECT COUNT(*) FROM conversation_threads t
                 WHERE t.username = u.username) AS thread_count,
                (SELECT COUNT(*) FROM conversations c
                 WHERE c.username = u.username) AS message_count,
                (SELECT COUNT(*) FROM uploads up
                 WHERE up.username = u.username) AS upload_count,
                COALESCE((SELECT m.count FROM message_usage m
                 WHERE m.username = u.username AND m.usage_date = ?), 0)
                    AS usage_today,
                (SELECT MAX(a.created_at) FROM audit_log a
                 WHERE a.username = u.username
                   AND a.event_type = 'auth.login.success') AS last_login,
                u.shared_cache_enabled,
                (SELECT COUNT(*) FROM refresh_tokens r
                 WHERE r.username = u.username
                   AND r.revoked = 0
                   AND r.expires_at > datetime('now')) AS active_sessions,
                (SELECT COUNT(*) FROM api_keys k
                 WHERE k.username = u.username
                   AND k.revoked = 0) AS active_api_keys
            FROM users u
            ORDER BY u.rowid ASC
            """,
            (usage_date,),
        ).fetchall()
    finally:
        conn.close()

    return [
        {
            "username": row[0],
            "role": row[1] or ROLE_USER,
            "two_factor_enabled": bool(row[2]),
            "thread_count": row[3],
            "message_count": row[4],
            "upload_count": row[5],
            "messages_today": row[6],
            "last_login": row[7],
            "shared_cache_enabled": bool(row[8]),
            "active_sessions": row[9],
            "active_api_keys": row[10],
        }
        for row in rows
    ]


# 🧠 delete user and ALL associated data (GDPR — right to erasure)
def delete_user(username: str):
    """Delete an account and every artifact tied to it.

    Returns the number of files removed from disk (0 if none).
    """
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT stored_filename FROM uploads WHERE username = ?", (username,))
    stored_files = [row[0] for row in cursor.fetchall()]

    cursor.execute("DELETE FROM users WHERE username = ?", (username,))
    cursor.execute("DELETE FROM message_feedback WHERE username = ?", (username,))
    cursor.execute("DELETE FROM memory WHERE username = ?", (username,))
    cursor.execute("DELETE FROM conversations WHERE username = ?", (username,))
    cursor.execute("DELETE FROM conversation_threads WHERE username = ?", (username,))
    # file_contents references uploads, so delete children before parents.
    cursor.execute(
        "DELETE FROM file_contents WHERE upload_id IN (SELECT id FROM uploads WHERE username = ?)",
        (username,),
    )
    cursor.execute("DELETE FROM uploads WHERE username = ?", (username,))
    cursor.execute("DELETE FROM login_attempts WHERE username = ?", (username,))
    cursor.execute("DELETE FROM refresh_tokens WHERE username = ?", (username,))
    # Personal API keys are credentials; they must not outlive the account.
    cursor.execute("DELETE FROM api_keys WHERE username = ?", (username,))
    cursor.execute("DELETE FROM message_usage WHERE username = ?", (username,))
    cursor.execute(
        "UPDATE invite_codes SET used_by = NULL, note = '' WHERE used_by = ?",
        (username,),
    )

    conn.commit()
    conn.close()

    removed = 0
    user_dir = os.path.join(UPLOAD_DIR, username)
    for stored_name in stored_files:
        path = os.path.join(user_dir, os.path.basename(stored_name or ""))
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed += 1
        except OSError as e:
            log(f"Could not delete upload file for {username}: {type(e).__name__}", level="error")

    try:
        if os.path.isdir(user_dir):
            for entry in os.listdir(user_dir):
                entry_path = os.path.join(user_dir, entry)
                if os.path.isfile(entry_path):
                    try:
                        os.remove(entry_path)
                        removed += 1
                    except OSError:
                        pass
            os.rmdir(user_dir)
    except OSError as e:
        log(f"Could not remove upload directory for {username}: {type(e).__name__}", level="error")

    delete_user_data_sync(username)
    return removed
