"""Reset one Cybertob account's password from this machine.

Run from the project root:

    py scripts/reset_password.py --username <username> --dry-run
    py scripts/reset_password.py --username <username>

The script generates a random temporary password, prints it exactly once,
and revokes every existing session for that account. It never prints a
hash and never writes the password to a log.

2FA is NOT touched. If the user also lost their authenticator, reset that
first with scripts/reset_2fa.py, then run this. In the private beta there
is no email delivery: send the temporary password over a private channel
you already trust, and ask the user to change it in the app afterwards.
"""

import argparse
import os
import secrets
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.audit import AuditEventType, audit_event
from backend.core.auth import revoke_all_refresh_tokens
from backend.core.db import get_connection
from backend.core.passwords import hash_password
from backend.core.totp import get_backup_codes_count, get_user_totp_status

# No confusing characters, still plenty of entropy at 20 characters.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"


def _generate_temp_password(length: int = 20) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def _user_exists(username: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM users WHERE username = ?", (username,))
    found = cursor.fetchone() is not None
    conn.close()
    return found


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Set a random temporary password and revoke all sessions.",
    )
    parser.add_argument("--username", required=True, help="Account to reset.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the account's status and change nothing.",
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
    print(
        f"{username}: 2FA enabled={status['enabled']}, "
        f"backup codes remaining={get_backup_codes_count(username)}"
    )

    if args.dry_run:
        print("Dry run: nothing changed.")
        return 0

    print("This will set a new random password and revoke every session.")
    if not args.yes:
        answer = input(f"Type {username} to confirm: ").strip()
        if answer != username:
            print("Cancelled.")
            return 1

    temporary_password = _generate_temp_password()

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE users SET password = ? WHERE username = ?",
            (hash_password(temporary_password), username),
        )
        changed = cursor.rowcount > 0
        conn.commit()
    finally:
        conn.close()

    if not changed:
        print(f"ERROR: could not update the password for {username}")
        return 1

    # A password reset must also end any session that was opened with the
    # old password (including a stolen refresh token).
    revoke_all_refresh_tokens(username)
    audit_event(
        AuditEventType.ADMIN_ACTION,
        username=username,
        ip=None,
        outcome="success",
        details={"action": "password_reset_local"},
        log_level="warning",
    )

    print("")
    print(f"Temporary password for {username}: {temporary_password}")
    print("")
    print("This is shown once. Send it over a private channel, not in a")
    print("group chat or a public issue. Every existing session was revoked.")
    if status["enabled"]:
        print("2FA is still on: the user also needs their authenticator app.")
    else:
        print("2FA is not enrolled yet; the next login will offer setup.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
