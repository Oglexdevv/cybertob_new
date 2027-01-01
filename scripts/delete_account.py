"""Delete one Cybertob account and every artifact tied to it.

This is the owner-side equivalent of the in-app "Delete account" button.
It reuses `delete_user()`, so the database rows, uploaded files on disk and
the private memory index are all removed in the same order as the normal
deletion path.

Usage (from the project root):

    py scripts/delete_account.py --username testuser --dry-run
    py scripts/delete_account.py --username testuser --yes

`--dry-run` only reads. Without `--yes` the script refuses to change
anything. Audit-log entries are deliberately kept for their 90-day
retention window: deleting rows from the middle of the tamper-evident hash
chain would destroy the evidence it exists to protect.
"""

import argparse
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.audit import AuditEventType, audit_event
from backend.core.config import UPLOAD_DIR
from backend.core.db import get_connection
from backend.core.users import delete_user


def _snapshot(username: str):
    """Read-only counts for the dry run and the confirmation output."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM users WHERE username = ?", (username,))
        exists = cursor.fetchone() is not None
        if not exists:
            return False, {}

        counts = {}
        for table in (
            "conversations",
            "conversation_threads",
            "memory",
            "uploads",
            "refresh_tokens",
            "login_attempts",
            "message_usage",
            "audit_log",
        ):
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} WHERE username = ?", (username,)
            )
            counts[table] = cursor.fetchone()[0]

        cursor.execute(
            "SELECT COUNT(*) FROM file_contents "
            "WHERE upload_id IN (SELECT id FROM uploads WHERE username = ?)",
            (username,),
        )
        counts["extracted_texts"] = cursor.fetchone()[0]

        cursor.execute(
            "SELECT COUNT(*) FROM invite_codes WHERE used_by = ?", (username,)
        )
        counts["invite_links"] = cursor.fetchone()[0]
        return True, counts
    finally:
        conn.close()


def _upload_files(username: str) -> int:
    user_dir = os.path.join(UPLOAD_DIR, username)
    if not os.path.isdir(user_dir):
        return 0
    return sum(
        1
        for entry in os.listdir(user_dir)
        if os.path.isfile(os.path.join(user_dir, entry))
    )


def _print_snapshot(username: str, counts: dict) -> None:
    print(f"Account: {username}")
    print(f"  conversations:        {counts.get('conversations', 0)}")
    print(f"  chat threads:         {counts.get('conversation_threads', 0)}")
    print(f"  remembered facts:     {counts.get('memory', 0)}")
    print(f"  uploads (database):   {counts.get('uploads', 0)}")
    print(f"  uploaded files:       {_upload_files(username)}")
    print(f"  extracted texts:      {counts.get('extracted_texts', 0)}")
    print(f"  live/old sessions:    {counts.get('refresh_tokens', 0)}")
    print(f"  login-attempt rows:   {counts.get('login_attempts', 0)}")
    print(f"  daily usage rows:     {counts.get('message_usage', 0)}")
    print(f"  invite links cleared: {counts.get('invite_links', 0)}")
    print(f"  audit events kept:    {counts.get('audit_log', 0)} (90-day retention)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Delete a Cybertob account and every artifact tied to it."
    )
    parser.add_argument("--username", required=True, help="exact account name")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would be deleted, change nothing",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="actually delete; without this the script refuses",
    )
    args = parser.parse_args()

    exists, counts = _snapshot(args.username)
    if not exists:
        print(f"No such account: {args.username}")
        return 1

    _print_snapshot(args.username, counts)

    if args.dry_run:
        print("\nDry run only. Nothing was changed.")
        return 0

    if not args.yes:
        print("\nRefusing to delete without --yes.")
        return 2

    print("\nDeleting...")
    removed_files = delete_user(args.username)

    # Record the owner-side action. The account rows are gone, but the
    # audit trail intentionally outlives deletion for 90 days.
    audit_event(
        AuditEventType.ACCOUNT_DELETE,
        username=args.username,
        ip=None,
        outcome="success",
        details={"source": "scripts/delete_account.py"},
        log_level="warning",
    )

    print(f"Deleted {args.username}.")
    print(f"Files removed from disk: {removed_files}")
    print("Audit events were kept for the 90-day retention window.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
