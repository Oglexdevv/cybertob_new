"""Remove data that belongs to accounts which no longer exist.

Cybertob deletes an account's rows, files and vector memory when the
account is deleted. Data can still be left behind by older test accounts
that were removed before that cleanup existed, or by direct database
surgery. The Slice 2 thread migration surfaced a few such rows on the
live database (test_user, user_0, user_1, user_2).

This script is deliberately conservative:

* `--dry-run` only counts; it changes nothing.
* Without `--yes` it refuses to delete.
* Audit rows are kept. They are covered by the 90-day retention window
  and deleting from the middle of the hash chain would destroy the
  tamper evidence the chain exists for.
* It never touches a username that still exists in `users`.

Run it before inviting beta users:

    py scripts/purge_orphan_data.py --dry-run
    py scripts/purge_orphan_data.py --yes
"""

from __future__ import annotations

import argparse
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.config import UPLOAD_DIR
from backend.core.db import get_connection
from backend.core.logger import log
from backend.core.vector_memory import delete_user_data_sync


DATA_TABLES = (
    "conversations",
    "conversation_threads",
    "memory",
    "refresh_tokens",
    "login_attempts",
    "message_usage",
)


def _orphans(conn) -> list:
    found = set()
    for table in DATA_TABLES:
        rows = conn.execute(
            f"SELECT DISTINCT username FROM {table} "
            "WHERE username NOT IN (SELECT username FROM users)"
        ).fetchall()
        found.update(row[0] for row in rows if row[0])

    rows = conn.execute(
        "SELECT DISTINCT username FROM uploads "
        "WHERE username NOT IN (SELECT username FROM users)"
    ).fetchall()
    found.update(row[0] for row in rows if row[0])

    rows = conn.execute(
        "SELECT DISTINCT used_by FROM invite_codes "
        "WHERE used_by IS NOT NULL AND used_by != '' "
        "AND used_by NOT IN (SELECT username FROM users)"
    ).fetchall()
    found.update(row[0] for row in rows if row[0])
    return sorted(found)


def _counts(conn, username: str) -> dict:
    counts = {}
    for table in DATA_TABLES:
        counts[table] = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE username = ?", (username,)
        ).fetchone()[0]
    counts["file_contents"] = conn.execute(
        "SELECT COUNT(*) FROM file_contents WHERE upload_id IN "
        "(SELECT id FROM uploads WHERE username = ?)",
        (username,),
    ).fetchone()[0]
    counts["uploads"] = conn.execute(
        "SELECT COUNT(*) FROM uploads WHERE username = ?", (username,)
    ).fetchone()[0]
    counts["invite_links"] = conn.execute(
        "SELECT COUNT(*) FROM invite_codes WHERE used_by = ?", (username,)
    ).fetchone()[0]
    counts["upload_files"] = _upload_files(username)
    return counts


def _upload_files(username: str) -> int:
    user_dir = os.path.join(UPLOAD_DIR, username)
    if not os.path.isdir(user_dir):
        return 0
    return sum(
        1
        for entry in os.listdir(user_dir)
        if os.path.isfile(os.path.join(user_dir, entry))
    )


def _print_counts(username: str, counts: dict) -> None:
    print(f"Orphan: {username}")
    for label, key in (
        ("chat messages", "conversations"),
        ("chat threads", "conversation_threads"),
        ("remembered facts", "memory"),
        ("uploads (database)", "uploads"),
        ("uploaded files", "upload_files"),
        ("extracted texts", "file_contents"),
        ("sessions", "refresh_tokens"),
        ("login-attempt rows", "login_attempts"),
        ("daily usage rows", "message_usage"),
        ("invite links cleared", "invite_links"),
    ):
        print(f"  {label:22s}{counts.get(key, 0)}")


def _remove_upload_dir(username: str) -> None:
    user_dir = os.path.join(UPLOAD_DIR, username)
    if not os.path.isdir(user_dir):
        return
    for entry in os.listdir(user_dir):
        path = os.path.join(user_dir, entry)
        if os.path.isfile(path):
            try:
                os.remove(path)
            except OSError as exc:
                log(f"Could not delete orphan upload {path}: {exc}", level="error")
    try:
        os.rmdir(user_dir)
    except OSError:
        pass


def _delete_orphan(conn, username: str) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "DELETE FROM file_contents WHERE upload_id IN "
            "(SELECT id FROM uploads WHERE username = ?)",
            (username,),
        )
        conn.execute("DELETE FROM uploads WHERE username = ?", (username,))
        conn.execute("DELETE FROM conversations WHERE username = ?", (username,))
        conn.execute(
            "DELETE FROM conversation_threads WHERE username = ?", (username,)
        )
        conn.execute("DELETE FROM memory WHERE username = ?", (username,))
        conn.execute("DELETE FROM refresh_tokens WHERE username = ?", (username,))
        conn.execute("DELETE FROM login_attempts WHERE username = ?", (username,))
        conn.execute("DELETE FROM message_usage WHERE username = ?", (username,))
        conn.execute(
            "UPDATE invite_codes SET used_by = NULL, note = '' WHERE used_by = ?",
            (username,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Delete data belonging to usernames that no longer exist."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would be removed, change nothing",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="actually delete; without this the script refuses",
    )
    args = parser.parse_args()

    conn = get_connection()
    try:
        orphans = _orphans(conn)
        if not orphans:
            print("No orphan data found. Nothing to do.")
            return 0

        total = 0
        for username in orphans:
            counts = _counts(conn, username)
            _print_counts(username, counts)
            total += counts.get("conversations", 0)

        print(f"\n{len(orphans)} orphan username(s), {total} chat message(s).")

        if args.dry_run:
            print("Dry run only. Nothing was changed.")
            return 0
        if not args.yes:
            print("Refusing to delete without --yes.")
            return 2

        for username in orphans:
            _delete_orphan(conn, username)
            _remove_upload_dir(username)
            delete_user_data_sync(username)
            print(f"Removed orphan data for {username}.")

        print("Done. Audit rows were kept for their 90-day retention window.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
