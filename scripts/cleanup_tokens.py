#!/usr/bin/env python3
# 🧹 DAILY CLEANUP SCRIPT
#
# Does three bounded housekeeping jobs:
#   1. Removes expired refresh tokens (they otherwise accumulate forever).
#   2. Prunes security-audit entries older than AUDIT_LOG_RETENTION_DAYS
#      (default 90 days; 0 keeps everything).
#   3. Prunes the shared search-derived caches and old daily quota rows
#      (see backend/core/retention.py). They are not tied to an account,
#      so account deletion cannot remove them.
#
# The pruning is safe for the audit hash chain: core/audit.py records the
# hash of the last deleted row, so every remaining entry still verifies.
# Entries older than the window are gone by design, not hidden — the
# cleanup itself is written back as an audit event.
#
# This runs from the "Cybertob Token Cleanup" scheduled task every day at
# 06:07. The task MUST have its WorkingDirectory set to the project root.
#
# Usage: py scripts/cleanup_tokens.py
# Cron example (daily at 3 AM): 0 3 * * * /path/to/venv/bin/python /path/to/scripts/cleanup_tokens.py

import os
import sys

# Ensure backend modules can be imported
_SCRIPT_DIR = os.path.dirname(__file__)
_PROJECT_ROOT = os.path.join(_SCRIPT_DIR, "..")
sys.path.insert(0, _PROJECT_ROOT)

# Set required env vars before importing backend modules
os.environ.setdefault("DB_PATH", os.path.join(_PROJECT_ROOT, "backend", "data", "cybertob.db"))
os.environ.setdefault("SECRET_KEY", "dev-secret-change-in-production")

from backend.core.audit import audit_event, cleanup_old_audit_events
from backend.core.auth import cleanup_expired_refresh_tokens
from backend.core.config import AUDIT_LOG_RETENTION_DAYS
from backend.core.logger import log
from backend.core.retention import run_retention_cleanup


def _cleanup_tokens() -> int:
    """Delete expired refresh tokens. Returns 0 on success, 1 on error."""
    try:
        deleted = cleanup_expired_refresh_tokens()
        if deleted:
            log(f"Cleaned up {deleted} expired refresh token(s)")
            print(f"[OK] Cleaned up {deleted} expired refresh token(s)")
        else:
            log("No expired refresh tokens to clean up")
            print("[OK] No expired refresh tokens to clean up")
        return 0
    except Exception as e:
        log(f"Token cleanup failed: {type(e).__name__}", level="error")
        print(f"[ERROR] Token cleanup failed: {type(e).__name__}", file=sys.stderr)
        return 1


def _cleanup_audit_log() -> int:
    """Prune old audit rows. Returns 0 on success, 1 on error."""
    if AUDIT_LOG_RETENTION_DAYS <= 0:
        print("[OK] Audit log retention is disabled (keeping every entry)")
        return 0

    try:
        pruned = cleanup_old_audit_events()
        if pruned:
            # Record the deletion in the log it just trimmed. This line is
            # deliberately data-free beyond the count and window.
            audit_event(
                "admin.action",
                outcome="success",
                details={
                    "action": "audit_retention_prune",
                    "deleted": pruned,
                    "retention_days": AUDIT_LOG_RETENTION_DAYS,
                },
            )
            log(
                f"Pruned {pruned} audit log entries older than "
                f"{AUDIT_LOG_RETENTION_DAYS} days"
            )
            print(
                f"[OK] Pruned {pruned} audit log entries older than "
                f"{AUDIT_LOG_RETENTION_DAYS} days"
            )
        else:
            print(
                f"[OK] No audit log entries older than "
                f"{AUDIT_LOG_RETENTION_DAYS} days"
            )
        return 0
    except Exception as e:
        log(f"Audit log cleanup failed: {type(e).__name__}", level="error")
        print(f"[ERROR] Audit log cleanup failed: {type(e).__name__}", file=sys.stderr)
        return 1


def _cleanup_retention() -> int:
    """Prune shared search caches and old daily quota rows.

    Returns 0 on success, 1 on error. The detail counts are printed but
    never include query text.
    """
    try:
        deleted = run_retention_cleanup()
        summary = ", ".join(
            f"{name}={count}" for name, count in deleted.items()
        )
        if any(deleted.values()):
            log(f"Retention cleanup removed {summary}")
            print(f"[OK] Retention cleanup removed {summary}")
        else:
            print("[OK] No expired shared-cache or usage rows to remove")
        return 0
    except Exception as e:
        log(f"Retention cleanup failed: {type(e).__name__}", level="error")
        print(f"[ERROR] Retention cleanup failed: {type(e).__name__}", file=sys.stderr)
        return 1


def main():
    """Run all cleanups and report a combined exit code."""
    token_status = _cleanup_tokens()
    audit_status = _cleanup_audit_log()
    retention_status = _cleanup_retention()
    return 1 if (token_status or audit_status or retention_status) else 0


if __name__ == "__main__":
    sys.exit(main())
