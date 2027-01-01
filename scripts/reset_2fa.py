"""Emergency local 2FA reset for one Cybertob account.

Run this only on the machine that holds the database, from the project root:

    py scripts/reset_2fa.py --username <username> --dry-run
    py scripts/reset_2fa.py --username <username>

It removes the account's TOTP secret and every backup code. Nothing is
printed that could be used to log in, and the account is audited.

Why this exists: with REQUIRE_2FA=true the in-app disable endpoint is
blocked, so losing the authenticator AND the backup codes would otherwise
lock the owner out for good. After a reset, re-enroll immediately:

    py scripts/enroll_2fa.py --username <username>

Scan the new QR code, store the new backup codes, then log in normally.
"""

import argparse
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.db import get_connection
from backend.core.totp import (
    disable_totp,
    get_backup_codes_count,
    get_user_totp_status,
)


def _user_exists(username: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM users WHERE username = ?", (username,))
    found = cursor.fetchone() is not None
    conn.close()
    return found


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Emergency: remove 2FA and backup codes for one account.",
    )
    parser.add_argument("--username", required=True, help="Account to reset.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the account's 2FA status and change nothing.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the typed confirmation (for scripted recovery).",
    )
    args = parser.parse_args()

    username = args.username
    if not _user_exists(username):
        print(f"ERROR: no such account: {username}")
        return 1

    status = get_user_totp_status(username)
    remaining = get_backup_codes_count(username)
    print(
        f"{username}: 2FA enabled={status['enabled']}, "
        f"backup codes remaining={remaining}"
    )

    if args.dry_run:
        print("Dry run: nothing changed.")
        return 0

    if not status["enabled"] and not status["has_secret"]:
        print("This account has no 2FA to reset.")
        return 0

    print("This permanently removes the TOTP secret and all backup codes.")
    if not args.yes:
        answer = input(f"Type {username} to confirm: ").strip()
        if answer != username:
            print("Cancelled.")
            return 1

    if not disable_totp(username):
        print(f"ERROR: could not reset 2FA for {username}")
        return 1

    print(f"2FA reset for {username}.")
    print(
        "REQUIRE_2FA is on, so this account cannot log in until it is "
        "enrolled again."
    )
    print(f"Next: py scripts/enroll_2fa.py --username {username}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
