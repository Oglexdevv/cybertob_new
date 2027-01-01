# 🧠 JWT + SESSION TOKENS
#
# Uses PyJWT instead of python-jose. python-jose 3.5.0 has an unfixed
# algorithm-confusion advisory (CVE-2024-33663 / GHSA-3qf3-8w2g-rqmx: a
# DER-encoded public key can bypass its algorithm check) and depends on
# `ecdsa`, which has its own advisory. PyJWT is maintained, only accepts
# the algorithm we explicitly pass, and has no such dependency.
#
# The HMAC secret and the HS256 algorithm are unchanged, so every token
# issued before this switch keeps working.

import jwt
from datetime import datetime, timedelta, timezone
import secrets

from backend.core.config import (
    SECRET_KEY,
    ALGORITHM,
    ACCESS_TOKEN_EXPIRE_MINUTES,
    REFRESH_TOKEN_EXPIRE_DAYS,
    MAX_ACTIVE_SESSIONS_PER_USER,
)
from backend.core.db import get_connection


def _create_token(user_id: str, token_type: str, expires_delta: timedelta, jti: str = None):
    expire = datetime.now(timezone.utc) + expires_delta
    payload = {
        "user_id": user_id,
        "type": token_type,
        "exp": expire,
    }
    if jti:
        payload["jti"] = jti
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def create_access_token(user_id: str):
    return _create_token(
        user_id, "access", timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )


def _enforce_session_cap(cursor, user_id: str, keep_jti: str) -> None:
    """Revoke the oldest live sessions when an account exceeds the cap.

    The newest MAX_ACTIVE_SESSIONS_PER_USER sessions survive. The token
    that was just issued is always kept, even if the clock is skewed.
    Rotation marks the old token revoked before inserting its replacement,
    so a normal refresh never pushes an account over the cap.
    """
    limit = MAX_ACTIVE_SESSIONS_PER_USER
    if limit <= 0:
        return
    cursor.execute(
        """
        UPDATE refresh_tokens
        SET revoked = 1
        WHERE username = ?
          AND revoked = 0
          AND jti != ?
          AND jti NOT IN (
              SELECT jti FROM refresh_tokens
              WHERE username = ? AND revoked = 0
              ORDER BY created_at DESC, rowid DESC
              LIMIT ?
          )
        """,
        (user_id, keep_jti, user_id, limit),
    )


def create_refresh_token(user_id: str, device_name: str = None, user_agent: str = None, ip_address: str = None):
    """Create a new refresh token with a unique JTI and store it with device info."""
    jti = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    now = datetime.now(timezone.utc).isoformat()

    # Store the refresh token in the database
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO refresh_tokens (jti, username, expires_at, device_name, user_agent, ip_address, created_at, last_used_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (jti, user_id, expires_at.isoformat(), device_name, user_agent, ip_address, now, now),
    )
    _enforce_session_cap(cursor, user_id, jti)
    conn.commit()
    conn.close()

    return _create_token(
        user_id, "refresh", timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS), jti=jti
    )


# Kept for backwards compatibility with any code still calling create_token()
def create_token(user_id: str):
    return create_access_token(user_id)


def _decode(token: str):
    """Decode a token, returning None for anything invalid."""
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        # Covers expired tokens, tampered tokens, malformed tokens and
        # wrong-algorithm tokens — all of them look like "not logged in".
        return None


def _verify_token(token: str, expected_type: str):
    payload = _decode(token)
    if not payload:
        return None

    if payload.get("type") != expected_type:
        # Someone is trying to use a refresh token to call /chat, or an
        # access token to call /refresh. Reject either case.
        return None

    return payload.get("user_id")


def verify_token(token: str):
    """Verifies an ACCESS token. Used by protected routes like /chat."""
    return _verify_token(token, "access")


def get_refresh_token_jti(token: str):
    """Return (user_id, jti) for a structurally valid refresh token.

    Does NOT check revocation or expiry — callers that need that use
    verify_refresh_token(). This exists so route code never has to touch
    the JWT library directly.
    """
    payload = _decode(token)
    if not payload or payload.get("type") != "refresh":
        return None, None
    user_id = payload.get("user_id")
    jti = payload.get("jti")
    if not user_id or not jti:
        return None, None
    return user_id, jti


def verify_refresh_token(token: str):
    """
    Verifies a REFRESH token with rotation and reuse detection.

    Returns:
        tuple: (user_id, new_refresh_token, reuse_detected, revoked_jti)
            - user_id: username if valid, None if invalid
            - new_refresh_token: new rotated token (None if reuse detected or invalid)
            - reuse_detected: True if token was already used (security event)
            - revoked_jti: the JTI that was revoked (for audit logging), None if not applicable
    """
    payload = _decode(token)
    if not payload:
        return None, None, False, None

    if payload.get("type") != "refresh":
        return None, None, False, None

    user_id = payload.get("user_id")
    jti = payload.get("jti")

    if not user_id or not jti:
        return None, None, False, None

    conn = get_connection()
    cursor = conn.cursor()

    # Look up the refresh token with device info
    cursor.execute(
        """
        SELECT revoked, expires_at, replaced_by_jti, device_name, user_agent, ip_address
        FROM refresh_tokens
        WHERE jti = ? AND username = ?
        """,
        (jti, user_id),
    )
    row = cursor.fetchone()

    if not row:
        conn.close()
        return None, None, False, None  # Token not found (never issued or cleaned up)

    revoked, expires_at_str, replaced_by_jti, device_name, user_agent, ip_address = row

    # Check expiration
    try:
        expires_at = datetime.fromisoformat(expires_at_str)
    except (TypeError, ValueError):
        conn.close()
        return None, None, False, None

    if datetime.now(timezone.utc) > expires_at:
        # Token expired — clean it up
        cursor.execute("DELETE FROM refresh_tokens WHERE jti = ?", (jti,))
        conn.commit()
        conn.close()
        return None, None, False, None

    if revoked:
        # REUSE DETECTED: This token was already used!
        # Revoke ALL refresh tokens for this user (potential token theft)
        cursor.execute(
            "UPDATE refresh_tokens SET revoked = 1 WHERE username = ? AND revoked = 0",
            (user_id,),
        )
        conn.commit()
        conn.close()
        # Return revoked JTI for audit logging by caller
        return user_id, None, True, jti

    # First use: update last_used_at on old token, then rotate
    now = datetime.now(timezone.utc).isoformat()
    cursor.execute(
        "UPDATE refresh_tokens SET last_used_at = ?, revoked = 1 WHERE jti = ?",
        (now, jti),
    )

    # Create new refresh token with preserved device info
    new_jti = secrets.token_urlsafe(32)
    new_expires_at = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    cursor.execute(
        """
        INSERT INTO refresh_tokens (jti, username, expires_at, replaced_by_jti, device_name, user_agent, ip_address, created_at, last_used_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_jti, user_id, new_expires_at.isoformat(), jti, device_name, user_agent, ip_address, now, now),
    )
    _enforce_session_cap(cursor, user_id, new_jti)
    conn.commit()
    conn.close()

    new_refresh_token = _create_token(
        user_id, "refresh", timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS), jti=new_jti
    )

    return user_id, new_refresh_token, False, jti


def revoke_refresh_token(token: str) -> bool:
    """Revoke one refresh token (used by POST /logout).

    Only the holder of the token can revoke it, so no access token is
    required — that keeps logout working even after the access token has
    expired. Returns True if a live token was revoked.
    """
    user_id, jti = get_refresh_token_jti(token)
    if not user_id or not jti:
        return False

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE refresh_tokens SET revoked = 1 WHERE jti = ? AND username = ? AND revoked = 0",
        (jti, user_id),
    )
    conn.commit()
    changed = cursor.rowcount > 0
    conn.close()
    return changed


def revoke_all_refresh_tokens(user_id: str):
    """Revoke all refresh tokens for a user (e.g., on logout, password change, security event)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE refresh_tokens SET revoked = 1 WHERE username = ? AND revoked = 0",
        (user_id,),
    )
    conn.commit()
    conn.close()


def cleanup_expired_refresh_tokens():
    """Remove expired refresh tokens from the database. Can be run periodically."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "DELETE FROM refresh_tokens WHERE expires_at < datetime('now')"
    )
    deleted = cursor.rowcount
    conn.commit()
    conn.close()
    return deleted


def get_active_sessions(user_id: str):
    """
    Get all active (non-revoked, non-expired) refresh tokens for a user.
    Returns list of dicts with session info.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT jti, device_name, user_agent, ip_address, created_at, last_used_at, expires_at
        FROM refresh_tokens
        WHERE username = ? AND revoked = 0 AND expires_at > datetime('now')
        ORDER BY created_at DESC
        """,
        (user_id,),
    )
    rows = cursor.fetchall()
    conn.close()

    sessions = []
    for row in rows:
        jti, device_name, user_agent, ip_address, created_at, last_used_at, expires_at = row
        sessions.append({
            "jti": jti,
            "device_name": device_name or "Unknown device",
            "user_agent": user_agent,
            "ip_address": ip_address,
            "created_at": created_at,
            "last_used_at": last_used_at,
            "expires_at": expires_at,
        })
    return sessions


def revoke_session(user_id: str, jti: str):
    """
    Revoke a specific refresh token (session) for a user.
    Returns True if the token was found and revoked, False otherwise.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE refresh_tokens SET revoked = 1 WHERE username = ? AND jti = ? AND revoked = 0",
        (user_id, jti),
    )
    conn.commit()
    changed = cursor.rowcount > 0
    conn.close()
    return changed


def update_session_last_used(jti: str):
    """Update the last_used_at timestamp for a refresh token."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE refresh_tokens SET last_used_at = ? WHERE jti = ?",
        (datetime.now(timezone.utc).isoformat(), jti),
    )
    conn.commit()
    conn.close()
