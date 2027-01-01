"""Enroll Cybertob accounts in TOTP 2FA.

Run from the project root, on the machine that holds the database:

    py scripts/enroll_2fa.py --dry-run          # list accounts, change nothing
    py scripts/enroll_2fa.py                    # enroll every account without 2FA

The script writes a local HTML page containing one QR code and one set of
backup codes per account. Scan every QR code into the authenticator app,
store the backup codes in a password manager, then delete the HTML file.

Why a local script instead of a web setup page: the app has no 2FA setup UI,
and a stolen password must not be enough to enroll an attacker's device.
This command requires access to the machine and the database.

The page is sensitive: it contains live TOTP secrets. It is written to the
OS temp directory with a random name, never into the repository.
"""

import argparse
import html
import os
import sys
import tempfile
from datetime import datetime

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

import pyotp

from backend.core.db import get_connection
from backend.core.totp import (
    _generate_backup_codes,
    enable_totp,
    generate_qr_code,
    generate_totp_secret,
    get_totp_uri,
    verify_totp_code,
)


def _selected_accounts(only_username: str | None):
    conn = get_connection()
    cursor = conn.cursor()
    if only_username:
        cursor.execute(
            "SELECT username, totp_enabled FROM users WHERE username = ?",
            (only_username,),
        )
    else:
        cursor.execute("SELECT username, totp_enabled FROM users ORDER BY username")
    rows = cursor.fetchall()
    conn.close()
    return rows


def _card(username: str, secret: str, backup_codes: list[str]) -> str:
    safe_user = html.escape(username)
    qr_data_uri = generate_qr_code(get_totp_uri(username, secret))
    code_items = "".join(
        f"<li><code>{html.escape(code)}</code></li>" for code in backup_codes
    )
    return f"""
    <section class="card">
      <h2>{safe_user}</h2>
      <img src="{qr_data_uri}" alt="QR code for {safe_user}" width="220" height="220">
      <details>
        <summary>Manual setup key (if the QR code will not scan)</summary>
        <code>{html.escape(secret)}</code>
      </details>
      <h3>Backup codes — each works once</h3>
      <ul class="codes">{code_items}</ul>
    </section>
    """


def _write_page(cards: list[str], enrolled: list[str], output: str) -> None:
    body = "\n".join(cards)
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cybertob 2FA enrollment</title>
<style>
  body {{ font-family: system-ui, sans-serif; background: #14110d; color: #f2e8d5;
         margin: 2rem auto; max-width: 900px; padding: 0 1rem; }}
  h1 {{ color: #d9b45b; }}
  .warn {{ color: #ffb4b4; font-weight: 700; }}
  .card {{ background: #1f1a13; border: 1px solid #4a3d28; border-radius: 12px;
           padding: 1.25rem; margin: 1.25rem 0; }}
  img {{ background: #fff; padding: 8px; border-radius: 8px; }}
  code {{ background: #000; color: #f2e8d5; padding: 2px 5px; border-radius: 4px; }}
  .codes {{ columns: 2; }}
  details {{ margin: 0.75rem 0; }}
</style>
</head>
<body>
  <h1>Cybertob 2FA enrollment</h1>
  <p class="warn">This page contains live 2FA secrets. Scan every QR code,
  save the backup codes, then delete this file.</p>
  <p>Generated {html.escape(datetime.now().strftime("%Y-%m-%d %H:%M"))}.
  Accounts in this batch: {len(enrolled)}.</p>
  {body}
</body>
</html>
"""
    with open(output, "w", encoding="utf-8") as handle:
        handle.write(page)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Enroll Cybertob accounts in TOTP 2FA.",
    )
    parser.add_argument(
        "--username",
        help="Enroll only this account (default: every account without 2FA).",
    )
    parser.add_argument(
        "--output",
        help="Write the enrollment page here (default: a random file in the temp folder).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List the accounts that would be enrolled, change nothing.",
    )
    args = parser.parse_args()

    rows = _selected_accounts(args.username)
    if not rows:
        print(f"ERROR: no such account: {args.username}")
        return 1

    pending = [(username, enabled) for username, enabled in rows if not enabled]
    already = [username for username, enabled in rows if enabled]

    if already:
        print("Already enrolled, left untouched: " + ", ".join(already))
    if not pending:
        print("Every selected account already has 2FA enabled.")
        return 0

    if args.dry_run:
        print("Would enroll: " + ", ".join(username for username, _ in pending))
        return 0

    # Generate everything first, write the page, then enable. If enabling
    # fails halfway, the owner still has the QR codes for the failed account.
    prepared = []
    for username, _enabled in pending:
        secret = generate_totp_secret()
        if not verify_totp_code(secret, pyotp.TOTP(secret).now()):
            print(f"ERROR: generated secret failed its self-check for {username}")
            return 1
        prepared.append((username, secret, _generate_backup_codes()))

    if args.output:
        output = os.path.abspath(args.output)
        os.makedirs(os.path.dirname(output), exist_ok=True)
    else:
        fd, output = tempfile.mkstemp(prefix="cybertob_2fa_", suffix=".html")
        os.close(fd)

    cards = [_card(username, secret, codes) for username, secret, codes in prepared]
    enrolled = [username for username, _secret, _codes in prepared]
    _write_page(cards, enrolled, output)

    for username, secret, codes in prepared:
        if not enable_totp(username, secret, codes):
            print(f"ERROR: could not enable 2FA for {username}")
            print(f"The QR page is still at {output}; fix the database and rerun.")
            return 1

    print(f"Enrolled {len(enrolled)} account(s): {', '.join(enrolled)}")
    print(f"Enrollment page: {output}")
    print("Scan every QR code, save the backup codes, then delete that file.")
    print("Set REQUIRE_2FA=true in .env only after the owner has scanned them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
