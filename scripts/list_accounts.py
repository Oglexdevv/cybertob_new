"""Read-only overview of Cybertob accounts for the private beta.

Run from the project root:

    py scripts/list_accounts.py
    py scripts/list_accounts.py --json

Nothing here changes the database, and no secret, password hash, TOTP
secret or backup code is ever printed. It is the quick way to answer
"who is enrolled?", "who is near their daily limit?" and "when did they
last log in?".
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.db import get_connection
from backend.core.quotas import get_message_usage
from backend.core.totp import get_backup_codes_count, get_user_totp_status


def _last_login(cursor, username: str) -> str:
    cursor.execute(
        """
        SELECT created_at FROM audit_log
        WHERE username = ? AND event_type LIKE 'auth.login.%'
          AND outcome = 'success'
        ORDER BY id DESC LIMIT 1
        """,
        (username,),
    )
    row = cursor.fetchone()
    return row[0] if row else "never"


def _active_api_keys(cursor, username: str) -> int:
    cursor.execute(
        "SELECT COUNT(*) FROM api_keys WHERE username = ? AND revoked = 0",
        (username,),
    )
    return int(cursor.fetchone()[0] or 0)


def _collect() -> list:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT username FROM users ORDER BY username")
        usernames = [row[0] for row in cursor.fetchall()]

        rows = []
        for username in usernames:
            status = get_user_totp_status(username)
            usage = get_message_usage(username)
            rows.append(
                {
                    "username": username,
                    "2fa": "on" if status["enabled"] else "off",
                    "backup_codes": get_backup_codes_count(username),
                    "messages_today": usage["used"],
                    "daily_limit": usage["limit"],
                    "active_api_keys": _active_api_keys(cursor, username),
                    "last_login_utc": _last_login(cursor, username),
                }
            )
        return rows
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="List Cybertob accounts.")
    parser.add_argument("--json", action="store_true", help="Machine-readable output.")
    args = parser.parse_args()

    rows = _collect()
    if args.json:
        print(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(), "accounts": rows}, indent=2))
        return 0

    if not rows:
        print("No accounts yet.")
        return 0

    header = f"{'USERNAME':<24} {'2FA':<4} {'CODES':>5} {'KEYS':>4} {'TODAY':>9}  LAST LOGIN (UTC)"
    print(header)
    print("-" * len(header))
    for row in rows:
        limit = row["daily_limit"]
        today = f"{row['messages_today']}/{limit}" if limit > 0 else f"{row['messages_today']}/∞"
        print(
            f"{row['username']:<24} {row['2fa']:<4} {row['backup_codes']:>5} "
            f"{row['active_api_keys']:>4} {today:>9}  {row['last_login_utc']}"
        )

    enrolled = sum(1 for row in rows if row["2fa"] == "on")
    print("")
    print(f"{len(rows)} account(s), {enrolled} with 2FA enrolled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
