# 🧠 TOTP 2FA — Time-based One-Time Password (RFC 6238)
#
# Implements TOTP 2FA using pyotp (Google Authenticator, Authy, etc.). Each
# user can enable 2FA by scanning a QR code. Once enabled, login requires
# both the password AND a 6-digit TOTP code.
#
# Security properties:
# - The TOTP secret is ENCRYPTED at rest (secret_box, key derived from
#   SECRET_KEY). A stolen database file alone does not let anyone mint
#   valid codes. Values written by older versions are plaintext and are
#   upgraded automatically the next time they are written.
# - Codes are valid for 30-second windows (±1 window for clock skew).
# - The QR code is generated server-side; the secret never appears in a URL.
# - Backup codes are single-use and stored as HMAC-SHA256 (keyed), not as a
#   bare hash that could be brute-forced offline.

import pyotp
import qrcode
import hmac
import io
import base64
import secrets
import json
import time
from typing import List, Tuple

from backend.core.db import get_connection
from backend.core.config import TOTP_ISSUER
from backend.core.audit import audit_event, AuditEventType
from backend.core.secret_box import encrypt_secret, decrypt_secret, hmac_code, code_matches


# Number of backup codes to generate when enabling 2FA
BACKUP_CODE_COUNT = 10
# Backup code length (alphanumeric, e.g., "A1B2C3D4")
BACKUP_CODE_LENGTH = 8

_ENC_PURPOSE = "totp"


def _generate_backup_codes(count: int = BACKUP_CODE_COUNT, length: int = BACKUP_CODE_LENGTH) -> List[str]:
    """Generate cryptographically secure backup codes."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # No confusing chars (O,0,I,1)
    return [
        "".join(secrets.choice(alphabet) for _ in range(length))
        for _ in range(count)
    ]


def _hash_backup_code(code: str) -> str:
    """Keyed hash for storage (HMAC-SHA256 with a SECRET_KEY-derived key)."""
    return hmac_code(code)


def _normalize_code(code: str) -> str:
    return (code or "").strip().upper()


def generate_totp_secret() -> str:
    """Generate a new TOTP secret (base32 encoded)."""
    return pyotp.random_base32()


def get_totp_uri(username: str, secret: str) -> str:
    """Generate the otpauth:// URI for QR code generation."""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=username, issuer_name=TOTP_ISSUER)


def generate_qr_code(uri: str) -> str:
    """
    Generate a QR code image as base64-encoded PNG.
    Returns data URI suitable for <img src="data:image/png;base64,...">
    """
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(uri)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    b64 = base64.b64encode(buf.read()).decode()
    return f"data:image/png;base64,{b64}"


def _match_totp_counter(secret: str, code: str, valid_window: int = 1) -> int | None:
    """
    Return the time-step that produced this code, or None.

    pyotp.verify() only says yes/no, which is not enough for replay
    protection: we need to remember which 30-second step was used. The
    comparison is constant-time, and the ±window allowance still handles
    clock skew between the phone and the server.
    """
    candidate = (code or "").strip()
    if not secret or not candidate:
        return None
    try:
        totp = pyotp.TOTP(secret)
        current = int(time.time()) // 30
        for offset in range(-valid_window, valid_window + 1):
            counter = current + offset
            expected = totp.at(counter * 30)
            if hmac.compare_digest(expected, candidate):
                return counter
    except Exception:
        return None
    return None


def verify_totp_code(secret: str, code: str, valid_window: int = 1) -> bool:
    """
    Verify a TOTP code against a secret.

    Args:
        secret: Base32-encoded TOTP secret (decrypted)
        code: 6-digit code from authenticator app
        valid_window: Number of 30-second windows to check before/after current
                      (1 = current ±30 seconds, allows for clock skew)

    Returns:
        True if code is valid, False otherwise
    """
    return _match_totp_counter(secret, code, valid_window) is not None


# 🧠 Pending setup secret (generated but not yet confirmed by a code)
#
# Stored encrypted, with totp_enabled still 0. Routes must use these two
# helpers instead of reading/writing users.totp_secret directly so the
# encryption can never be bypassed by accident.

def store_pending_totp_secret(username: str, secret: str) -> None:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET totp_secret = ?, totp_enabled = 0, last_totp_counter = NULL "
        "WHERE username = ?",
        (encrypt_secret(secret, _ENC_PURPOSE), username),
    )
    conn.commit()
    conn.close()


def get_pending_totp_secret(username: str) -> str:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT totp_secret FROM users WHERE username = ?", (username,))
    row = cursor.fetchone()
    conn.close()
    if not row or not row[0]:
        return ""
    return decrypt_secret(row[0], _ENC_PURPOSE)


def get_user_totp_status(username: str) -> dict:
    """Get user's 2FA status (enabled, has_secret)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT totp_secret, totp_enabled FROM users WHERE username = ?",
        (username,),
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        return {"enabled": False, "has_secret": False}

    secret, enabled = row
    return {
        "enabled": bool(enabled),
        "has_secret": bool(secret),
    }


def enable_totp(username: str, secret: str, backup_codes: List[str]) -> bool:
    """
    Enable TOTP for a user, storing the secret encrypted and backup codes hashed.
    Returns True on success.
    """
    conn = get_connection()
    cursor = conn.cursor()

    hashed_codes = [_hash_backup_code(c) for c in backup_codes]
    backup_codes_json = json.dumps(hashed_codes)

    cursor.execute(
        """
        UPDATE users
        SET totp_secret = ?, totp_enabled = 1, backup_codes = ?,
            last_totp_counter = NULL
        WHERE username = ?
        """,
        (encrypt_secret(secret, _ENC_PURPOSE), backup_codes_json, username),
    )

    conn.commit()
    success = cursor.rowcount > 0
    conn.close()

    if success:
        audit_event(
            AuditEventType.ADMIN_ACTION,
            username=username,
            ip=None,
            outcome="success",
            details={"action": "2fa_enabled"},
            log_level="warning",
        )
    return success


def disable_totp(username: str) -> bool:
    """Disable TOTP for a user, clearing secret and backup codes."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "UPDATE users SET totp_secret = NULL, totp_enabled = 0, backup_codes = NULL, "
        "last_totp_counter = NULL WHERE username = ?",
        (username,),
    )

    conn.commit()
    success = cursor.rowcount > 0
    conn.close()

    if success:
        audit_event(
            AuditEventType.ADMIN_ACTION,
            username=username,
            ip=None,
            outcome="success",
            details={"action": "2fa_disabled"},
            log_level="warning",
        )
    return success


def verify_totp_or_backup(username: str, code: str) -> Tuple[bool, str]:
    """
    Verify either a TOTP code or a backup code.

    Returns:
        (success: bool, method: str) where method is "totp" or "backup"
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT totp_secret, totp_enabled, backup_codes FROM users WHERE username = ?",
        (username,),
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        return False, "none"

    stored_secret, enabled, backup_codes_json = row

    if not enabled or not stored_secret:
        return False, "none"

    secret = decrypt_secret(stored_secret, _ENC_PURPOSE)

    # Try TOTP first. The UPDATE is the claim: it succeeds only if this
    # time-step is newer than the last accepted one. Two concurrent
    # logins with the same code cannot both win.
    counter = _match_totp_counter(secret, code)
    if counter is not None:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE users SET last_totp_counter = ? "
            "WHERE username = ? AND (last_totp_counter IS NULL OR last_totp_counter < ?)",
            (counter, username, counter),
        )
        conn.commit()
        claimed = cursor.rowcount == 1
        conn.close()
        if claimed:
            return True, "totp"
        # A replayed TOTP code is not accepted as a backup code, but the
        # normal backup check below will simply not match it.

    # Try backup code (single-use)
    if backup_codes_json:
        try:
            hashed_codes = json.loads(backup_codes_json)
        except (TypeError, ValueError):
            hashed_codes = []

        candidate = _normalize_code(code)
        if candidate:
            for stored_hash in list(hashed_codes):
                if code_matches(candidate, stored_hash):
                    hashed_codes.remove(stored_hash)
                    new_backup_codes_json = json.dumps(hashed_codes)
                    conn = get_connection()
                    cursor = conn.cursor()
                    cursor.execute(
                        "UPDATE users SET backup_codes = ? WHERE username = ?",
                        (new_backup_codes_json, username),
                    )
                    conn.commit()
                    conn.close()

                    audit_event(
                        AuditEventType.ADMIN_ACTION,
                        username=username,
                        ip=None,
                        outcome="success",
                        details={"action": "2fa_backup_code_used", "remaining_codes": len(hashed_codes)},
                        log_level="warning",
                    )
                    return True, "backup"

    return False, "none"


def get_backup_codes_count(username: str) -> int:
    """Get number of remaining backup codes for a user."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT backup_codes FROM users WHERE username = ?", (username,))
    row = cursor.fetchone()
    conn.close()

    if not row or not row[0]:
        return 0

    try:
        return len(json.loads(row[0]))
    except (TypeError, ValueError):
        return 0


def regenerate_backup_codes(username: str) -> List[str]:
    """Generate new backup codes, invalidating old ones."""
    new_codes = _generate_backup_codes()
    hashed_codes = [_hash_backup_code(c) for c in new_codes]
    backup_codes_json = json.dumps(hashed_codes)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET backup_codes = ? WHERE username = ?",
        (backup_codes_json, username),
    )
    conn.commit()
    conn.close()

    audit_event(
        AuditEventType.ADMIN_ACTION,
        username=username,
        ip=None,
        outcome="success",
        details={"action": "2fa_backup_codes_regenerated"},
        log_level="warning",
    )

    return new_codes
