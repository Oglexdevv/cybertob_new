# 🧠 SECURITY AUDIT EVENTS
#
# Structured, tamper-evident logging of security-relevant events.
# Events are written to the database (audit_log table) AND emitted
# via the standard logger (which redacts sensitive data and writes
# to rotating log files).
#
# Design goals:
# - Structured: each event has a type, actor, outcome, and details JSON
# - Immutable by design: normal code only appends. The single exception is
#   the documented retention cleanup, which records a hash checkpoint so
#   the remaining chain still verifies.
# - Tamper-evident: hash chain links each entry to the previous one
# - Queryable: indexed by timestamp, event_type, username for fast lookup
# - Redacted: logger filter strips IPs, tokens, passwords before file output
# - Lightweight: synchronous write, no external dependencies

from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
import json
import hashlib
import threading

from backend.core.config import AUDIT_LOG_RETENTION_DAYS
from backend.core.db import get_connection
from backend.core.logger import log


# ── Event Types ────────────────────────────────────────────────────────────
#
# Naming convention: <domain>.<action>.<outcome>
# Domain: auth, account, token, upload, admin
# Action: login, logout, refresh, create, delete, revoke, lock, unlock, export
# Outcome: success, failure, blocked, reuse_detected

class AuditEventType:
    # Auth events
    AUTH_LOGIN_SUCCESS = "auth.login.success"
    AUTH_LOGIN_FAILURE = "auth.login.failure"
    AUTH_LOGIN_BLOCKED = "auth.login.blocked"          # account locked
    AUTH_LOGOUT = "auth.logout"
    AUTH_SIGNUP_SUCCESS = "auth.signup.success"
    AUTH_SIGNUP_FAILURE = "auth.signup.failure"

    # Token events
    TOKEN_REFRESH_SUCCESS = "token.refresh.success"
    TOKEN_REFRESH_FAILURE = "token.refresh.failure"
    TOKEN_REFRESH_REUSE_DETECTED = "token.refresh.reuse_detected"
    TOKEN_REVOKE_ALL = "token.revoke_all"
    TOKEN_ACCESS_REJECTED = "token.access.rejected"     # access token used at refresh endpoint

    # Account events
    ACCOUNT_DELETE = "account.delete"
    ACCOUNT_EXPORT = "account.export"
    ACCOUNT_LOCK = "account.lock"
    ACCOUNT_UNLOCK = "account.unlock"
    ACCOUNT_PASSWORD_CHANGE = "account.password_change"
    ACCOUNT_PREFERENCE_CHANGE = "account.preference_change"
    ACCOUNT_API_KEY_CREATE = "account.api_key.create"
    ACCOUNT_API_KEY_REVOKE = "account.api_key.revoke"

    # Upload events
    UPLOAD_CREATE = "upload.create"
    UPLOAD_DELETE = "upload.delete"
    UPLOAD_ACCESS = "upload.access"

    # Admin events (for future use)
    ADMIN_ACTION = "admin.action"


def _compute_entry_hash(event_type: str, username: Optional[str], ip: Optional[str],
                         outcome: str, details: Dict[str, Any], created_at: str,
                         prev_hash: Optional[str]) -> str:
    """
    Compute SHA-256 hash of an audit entry for hash chaining.
    
    The hash covers all immutable fields plus the previous entry's hash,
    creating a cryptographic chain that makes tampering detectable.
    """
    # Create a canonical representation
    canonical = {
        "event_type": event_type,
        "username": username,
        "ip_address": ip,
        "outcome": outcome,
        "details": details,
        "created_at": created_at,
        "prev_hash": prev_hash,
    }
    # Use compact JSON for deterministic serialization
    canonical_json = json.dumps(canonical, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical_json.encode()).hexdigest()


def _get_latest_hash(conn=None) -> Optional[str]:
    """Get the stored hash of the most recent audit entry.

    Pass the connection holding the write transaction so the read sees the
    same snapshot as the insert. Without that, two concurrent writers could
    both read the same predecessor (see ``_write_audit_event``).
    """
    close_after = conn is None
    if conn is None:
        conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT prev_hash FROM audit_log ORDER BY id DESC LIMIT 1"
    )
    row = cursor.fetchone()
    if close_after:
        conn.close()
    return row[0] if row and row[0] else None


# One writer at a time inside this process. The database-level BEGIN
# IMMEDIATE below also covers the daily cleanup script (a separate process).
_audit_write_lock = threading.Lock()


def _write_audit_event(
    event_type: str,
    username: Optional[str],
    ip: Optional[str],
    outcome: str,
    details: Dict[str, Any],
) -> int:
    """
    Write an audit event to the database with hash chaining.
    Returns the audit_log row ID.

    The read of the previous hash and the insert must be one atomic step.
    Before this was fixed, concurrent requests (e.g. several browser tabs
    refreshing at once) read the same predecessor and all chained to it,
    producing rows that verify_audit_chain() correctly flagged as broken.
    BEGIN IMMEDIATE takes SQLite's write lock before the read, so no other
    thread or process can slip an entry in between.
    """
    conn = get_connection()
    cursor = conn.cursor()

    with _audit_write_lock:
        try:
            cursor.execute("BEGIN IMMEDIATE")
            created_at = datetime.now(timezone.utc).isoformat()
            prev_hash = _get_latest_hash(conn)
            entry_hash = _compute_entry_hash(
                event_type, username, ip, outcome, details, created_at, prev_hash
            )

            cursor.execute(
                """
                INSERT INTO audit_log (event_type, username, ip_address, outcome, details, created_at, prev_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_type,
                    username,
                    ip,
                    outcome,
                    json.dumps(details, separators=(",", ":")),
                    created_at,
                    entry_hash,
                ),
            )
            conn.commit()
            return cursor.lastrowid
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def audit_event(
    event_type: str,
    username: Optional[str] = None,
    ip: Optional[str] = None,
    outcome: str = "success",
    details: Optional[Dict[str, Any]] = None,
    log_level: str = "info",
) -> int:
    """
    Record a security audit event.

    Args:
        event_type: One of AuditEventType constants
        username: Actor username (None for anonymous/unauthenticated)
        ip: Client IP address (will be redacted in log files)
        outcome: "success", "failure", "blocked", "reuse_detected"
        details: Additional structured data (JSON-serializable)
        log_level: "info", "warning", "error" for the logger

    Returns:
        The audit_log row ID
    """
    if details is None:
        details = {}

    # Write to database (immutable, queryable)
    audit_id = _write_audit_event(event_type, username, ip, outcome, details)

    # Also emit to logger (redacted, human-readable, goes to file + console)
    log_msg = (
        f"AUDIT event={event_type} user={username or 'anonymous'} "
        f"ip={ip or 'unknown'} outcome={outcome} details={json.dumps(details, separators=(',', ':'))}"
    )
    log(log_msg, level=log_level)

    return audit_id


# ── Convenience Functions for Common Events ─────────────────────────────────

def audit_login_success(username: str, ip: str, method: str = "password") -> int:
    return audit_event(
        AuditEventType.AUTH_LOGIN_SUCCESS,
        username=username,
        ip=ip,
        outcome="success",
        details={"method": method},
    )


def audit_login_failure(username: str, ip: str, reason: str = "invalid_credentials") -> int:
    return audit_event(
        AuditEventType.AUTH_LOGIN_FAILURE,
        username=username,
        ip=ip,
        outcome="failure",
        details={"reason": reason},
        log_level="warning",
    )


def audit_login_blocked(username: str, ip: str) -> int:
    return audit_event(
        AuditEventType.AUTH_LOGIN_BLOCKED,
        username=username,
        ip=ip,
        outcome="blocked",
        details={},
        log_level="warning",
    )


def audit_logout(username: str, ip: Optional[str] = None) -> int:
    return audit_event(
        AuditEventType.AUTH_LOGOUT,
        username=username,
        ip=ip,
        outcome="success",
        details={},
    )


def audit_signup_success(username: str, ip: str) -> int:
    return audit_event(
        AuditEventType.AUTH_SIGNUP_SUCCESS,
        username=username,
        ip=ip,
        outcome="success",
        details={},
    )


def audit_signup_failure(ip: str, reason: str, username: Optional[str] = None) -> int:
    return audit_event(
        AuditEventType.AUTH_SIGNUP_FAILURE,
        username=username,
        ip=ip,
        outcome="failure",
        details={"reason": reason},
        log_level="warning",
    )


def audit_refresh_success(username: str, ip: str, rotated: bool = True) -> int:
    return audit_event(
        AuditEventType.TOKEN_REFRESH_SUCCESS,
        username=username,
        ip=ip,
        outcome="success",
        details={"rotated": rotated},
    )


def audit_refresh_failure(username: Optional[str], ip: str, reason: str) -> int:
    return audit_event(
        AuditEventType.TOKEN_REFRESH_FAILURE,
        username=username,
        ip=ip,
        outcome="failure",
        details={"reason": reason},
        log_level="warning",
    )


def audit_refresh_reuse_detected(username: str, ip: str, jti: str) -> int:
    return audit_event(
        AuditEventType.TOKEN_REFRESH_REUSE_DETECTED,
        username=username,
        ip=ip,
        outcome="reuse_detected",
        details={"revoked_jti": jti},
        log_level="error",
    )


def audit_revoke_all_tokens(username: str, ip: Optional[str] = None, reason: str = "security_event") -> int:
    return audit_event(
        AuditEventType.TOKEN_REVOKE_ALL,
        username=username,
        ip=ip,
        outcome="success",
        details={"reason": reason},
        log_level="warning",
    )


def audit_access_token_rejected(username: Optional[str], ip: str) -> int:
    return audit_event(
        AuditEventType.TOKEN_ACCESS_REJECTED,
        username=username,
        ip=ip,
        outcome="failure",
        details={"reason": "access_token_used_at_refresh_endpoint"},
        log_level="warning",
    )


def audit_account_delete(username: str, ip: str) -> int:
    return audit_event(
        AuditEventType.ACCOUNT_DELETE,
        username=username,
        ip=ip,
        outcome="success",
        details={},
        log_level="warning",
    )


def audit_account_export(username: str, ip: str) -> int:
    return audit_event(
        AuditEventType.ACCOUNT_EXPORT,
        username=username,
        ip=ip,
        outcome="success",
        details={},
    )


def audit_account_lock(username: str, ip: str, failed_attempts: int) -> int:
    return audit_event(
        AuditEventType.ACCOUNT_LOCK,
        username=username,
        ip=ip,
        outcome="success",
        details={"failed_attempts": failed_attempts},
        log_level="warning",
    )


def audit_account_unlock(username: str) -> int:
    return audit_event(
        AuditEventType.ACCOUNT_UNLOCK,
        username=username,
        ip=None,
        outcome="success",
        details={},
    )


def audit_password_change(username: str, ip: str) -> int:
    return audit_event(
        AuditEventType.ACCOUNT_PASSWORD_CHANGE,
        username=username,
        ip=ip,
        outcome="success",
        details={},
        log_level="warning",
    )


def audit_upload_create(username: str, ip: str, filename: str, size_bytes: int) -> int:
    return audit_event(
        AuditEventType.UPLOAD_CREATE,
        username=username,
        ip=ip,
        outcome="success",
        details={"filename": filename, "size_bytes": size_bytes},
    )


def audit_upload_delete(username: str, ip: str, upload_id: int) -> int:
    return audit_event(
        AuditEventType.UPLOAD_DELETE,
        username=username,
        ip=ip,
        outcome="success",
        details={"upload_id": upload_id},
    )


def audit_upload_access(username: str, ip: str, upload_id: int) -> int:
    return audit_event(
        AuditEventType.UPLOAD_ACCESS,
        username=username,
        ip=ip,
        outcome="success",
        details={"upload_id": upload_id},
    )


# ── Retention cleanup ───────────────────────────────────────────────────────

def cleanup_old_audit_events(retention_days: Optional[int] = None) -> int:
    """Delete audit entries older than the retention window.

    Returns the number of rows deleted. ``retention_days <= 0`` disables
    pruning and deletes nothing.

    Why a checkpoint is required: every entry's hash covers the previous
    entry's hash. Simply deleting the oldest rows would leave the new first
    row committed to a predecessor that no longer exists, so the chain would
    look "broken" even though nothing was tampered with. Before deleting, the
    id and hash of the last row being removed are stored in
    ``audit_retention_state``, and verification starts from that checkpoint.

    Honest limitation: entries inside the retention window remain fully
    tamper-evident, but history older than the window is gone by design.
    The checkpoint makes an accidental deletion detectable; it cannot make
    deleted history recoverable.
    """
    days = AUDIT_LOG_RETENTION_DAYS if retention_days is None else retention_days
    if days <= 0:
        return 0

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, prev_hash FROM audit_log "
        "WHERE created_at < ? ORDER BY id DESC LIMIT 1",
        (cutoff,),
    )
    anchor = cursor.fetchone()
    if anchor is None:
        conn.close()
        return 0

    anchor_id, anchor_hash = anchor

    # Delete by id, not by timestamp, so the checkpoint and the deletion
    # cover exactly the same contiguous prefix of the chain. (created_at
    # could be non-monotonic after a clock change; ids cannot be.)
    cursor.execute("DELETE FROM audit_log WHERE id <= ?", (anchor_id,))
    deleted = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    cursor.execute(
        """
        INSERT OR REPLACE INTO audit_retention_state
            (id, last_pruned_id, last_pruned_hash, pruned_at)
        VALUES (1, ?, ?, ?)
        """,
        (
            anchor_id,
            anchor_hash or "",
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    return deleted


# ── Query Functions ──────────────────────────────────────────────────────────

def get_audit_events(
    username: Optional[str] = None,
    event_type: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Dict[str, Any]]:
    """
    Query audit events with optional filters.
    Returns list of dicts with keys: id, event_type, username, ip_address, outcome, details, created_at
    """
    conn = get_connection()
    cursor = conn.cursor()

    conditions = []
    params = []

    if username:
        conditions.append("username = ?")
        params.append(username)
    if event_type:
        conditions.append("event_type = ?")
        params.append(event_type)
    if start_time:
        conditions.append("created_at >= ?")
        params.append(start_time)
    if end_time:
        conditions.append("created_at <= ?")
        params.append(end_time)

    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

    query = f"""
        SELECT id, event_type, username, ip_address, outcome, details, created_at
        FROM audit_log
        {where_clause}
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    """
    params.extend([limit, offset])

    cursor.execute(query, params)
    rows = cursor.fetchall()
    conn.close()

    return [
        {
            "id": row[0],
            "event_type": row[1],
            "username": row[2],
            "ip_address": row[3],
            "outcome": row[4],
            "details": json.loads(row[5]) if row[5] else {},
            "created_at": row[6],
        }
        for row in rows
    ]


def get_audit_event_count(
    username: Optional[str] = None,
    event_type: Optional[str] = None,
) -> int:
    """Get total count of audit events matching filters."""
    conn = get_connection()
    cursor = conn.cursor()

    conditions = []
    params = []

    if username:
        conditions.append("username = ?")
        params.append(username)
    if event_type:
        conditions.append("event_type = ?")
        params.append(event_type)

    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

    query = f"SELECT COUNT(*) FROM audit_log {where_clause}"
    cursor.execute(query, params)
    count = cursor.fetchone()[0]
    conn.close()
    return count


def verify_audit_chain() -> Dict[str, Any]:
    """
    Verify the integrity of the audit log hash chain.

    If retention cleanup has pruned old rows, verification starts from the
    stored checkpoint instead of from genesis. Entries inside the retention
    window are still checked end-to-end.

    Returns:
        Dict with:
        - valid: True if chain is intact
        - checked: number of entries verified
        - broken_at: entry ID where chain breaks (if any)
        - expected_hash: expected hash at break point
        - actual_hash: actual hash stored at break point
        - legacy_rows_skipped: leading rows written before hash chaining
          existed (they have no stored hash and cannot be verified)
        - retention_checkpoint: id of the last pruned row, or None
    """
    conn = get_connection()
    cursor = conn.cursor()

    checkpoint_id = None
    prev_hash = None
    cursor.execute(
        "SELECT last_pruned_id, last_pruned_hash "
        "FROM audit_retention_state WHERE id = 1"
    )
    checkpoint = cursor.fetchone()
    if checkpoint:
        checkpoint_id, checkpoint_hash = checkpoint
        prev_hash = checkpoint_hash or None

        # Rows at or before the checkpoint should have been deleted. If any
        # are present, they were inserted outside the normal append path.
        cursor.execute(
            "SELECT COUNT(*) FROM audit_log WHERE id <= ?", (checkpoint_id,)
        )
        if cursor.fetchone()[0]:
            conn.close()
            return {
                "valid": False,
                "checked": 0,
                "broken_at": checkpoint_id,
                "reason": "rows_before_retention_checkpoint",
                "retention_checkpoint": checkpoint_id,
            }

    cursor.execute("""
        SELECT id, event_type, username, ip_address, outcome, details, created_at, prev_hash
        FROM audit_log
        ORDER BY id ASC
    """)
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        return {
            "valid": True,
            "checked": 0,
            "broken_at": None,
            "legacy_rows_skipped": 0,
            "retention_checkpoint": checkpoint_id,
        }

    # Rows written before the prev_hash column existed have no stored hash.
    # They form a contiguous prefix and cannot be verified, so skip them and
    # start at the first chained entry. A NULL hash in the middle of hashed
    # rows is NOT skipped — it fails the comparison below, so this cannot be
    # used to hide tampering.
    legacy_skipped = 0
    if prev_hash is None:
        while rows and rows[0][7] is None:
            rows.pop(0)
            legacy_skipped += 1
        if legacy_skipped and not rows:
            return {
                "valid": False,
                "checked": 0,
                "broken_at": None,
                "reason": "no_hashed_entries",
                "legacy_rows_skipped": legacy_skipped,
                "retention_checkpoint": checkpoint_id,
            }

    for i, row in enumerate(rows):
        entry_id, event_type, username, ip, outcome, details_json, created_at, stored_hash = row
        details = json.loads(details_json) if details_json else {}

        expected_hash = _compute_entry_hash(event_type, username, ip, outcome, details, created_at, prev_hash)

        if stored_hash != expected_hash:
            return {
                "valid": False,
                "checked": i,
                "broken_at": entry_id,
                "expected_hash": expected_hash,
                "actual_hash": stored_hash,
                "retention_checkpoint": checkpoint_id,
            }

        prev_hash = stored_hash

    return {
        "valid": True,
        "checked": len(rows),
        "broken_at": None,
        "legacy_rows_skipped": legacy_skipped,
        "retention_checkpoint": checkpoint_id,
    }