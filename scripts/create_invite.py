"""Create, list, or revoke one-time Cybertob invite codes.

Examples
--------
    py scripts/create_invite.py --note "beta - Maria"
    py scripts/create_invite.py --count 5 --days 7 --note "beta wave 1"
    py scripts/create_invite.py --list
    py scripts/create_invite.py --revoke CYB-ABCD-EFGH-JKLM

The plaintext code is printed ONCE. Only a keyed HMAC is stored, so it
cannot be recovered later. Send it to the invitee through a private
channel; do not paste it into a public issue or commit it.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.core.invites import (  # noqa: E402
    create_invite,
    list_invites,
    revoke_invite,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Cybertob invite codes")
    parser.add_argument("--count", type=int, default=1, help="How many codes to create")
    parser.add_argument("--days", type=int, default=None, help="Days until expiry (0 = never)")
    parser.add_argument("--note", default="", help="Who/what the invite is for")
    parser.add_argument("--list", action="store_true", help="Show recent invite status")
    parser.add_argument("--revoke", metavar="CODE", help="Revoke an unused code")
    args = parser.parse_args()

    if args.list:
        rows = list_invites()
        if not rows:
            print("No invite codes yet.")
            return 0
        print(f"{'id':8}  {'created':19}  {'status':8}  {'used_by':16}  note")
        for row in rows:
            if row["revoked"]:
                status = "revoked"
            elif row["used_at"]:
                status = "used"
            else:
                status = "unused"
            print(
                f"{row['id']:8}  {row['created_at'][:19]:19}  {status:8}  "
                f"{(row['used_by'] or '-'):16}  {row['note']}"
            )
        return 0

    if args.revoke:
        if revoke_invite(args.revoke):
            print("Invite revoked.")
            return 0
        print("No unused invite matched that code.")
        return 1

    if args.count < 1 or args.count > 50:
        parser.error("--count must be between 1 and 50")

    print("New invite code(s) — copy them now, they are not stored in plaintext:\n")
    for _ in range(args.count):
        code = create_invite(note=args.note, expires_days=args.days)
        print(f"  {code}")
    print("\nSend each code privately. They are single-use.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
