# 🧠 DECRYPT A CYBERTOB BACKUP
#
# The nightly backup task (scripts/backup_db.py) writes encrypted archives
# named cybertob_backup_<date>.zip.enc. They are AES-256-GCM encrypted with
# BACKUP_ENCRYPTION_KEY from .env, so they cannot be opened by double-
# clicking — that is the point. This helper turns one back into a normal
# .zip so it can be inspected or restored.
#
# Usage (from the project root):
#
#   py scripts/decrypt_backup.py --list
#       Show the encrypted backups and the fingerprint of the configured key.
#
#   py scripts/decrypt_backup.py backups/cybertob_backup_2026-11-01_06-00-00.zip.enc
#       Decrypt to backups/restored/<same name>.zip and check the zip is
#       complete. A wrong key or a damaged archive is reported, never
#       half-written.
#
#   py scripts/decrypt_backup.py <archive> --out C:\some\folder\backup.zip
#       Choose the output path yourself.
#
# Restoring: stop the backend first (restart_backend.bat manages it), then
# copy cybertob.db into backend/data/, the uploads/ folder into
# backend/data/uploads/, and the chroma/ folder into backend/data/chroma/.
# Keep the old files until the restored copy has been checked.
#
# Honest limitation: the key lives in .env on this machine. That protects
# copies of the backup, not someone who already has full access to the
# running laptop. Keep a copy of the key in a password manager — without
# it these archives cannot be recovered by anyone.

import argparse
import os
import sys
import zipfile
from datetime import datetime

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.backup_crypto import (
    BackupCryptoError,
    decrypt_file,
    key_fingerprint,
    looks_encrypted,
)
from backend.core.config import BACKUP_ENCRYPTION_KEY

BACKUP_DIR = os.path.join(_PROJECT_ROOT, "backups")
RESTORE_DIR = os.path.join(BACKUP_DIR, "restored")


def _fail(message: str) -> int:
    print(f"ERROR: {message}")
    return 1


def _list_backups() -> int:
    if not BACKUP_ENCRYPTION_KEY:
        return _fail(
            "BACKUP_ENCRYPTION_KEY is not set in .env — there is no key to "
            "decrypt with."
        )

    try:
        names = sorted(os.listdir(BACKUP_DIR))
    except OSError:
        return _fail(f"No backups folder found at {BACKUP_DIR}")

    archives = [n for n in names if n.startswith("cybertob_") and n.endswith(".enc")]
    print(f"Key fingerprint: {key_fingerprint(BACKUP_ENCRYPTION_KEY)}")
    if not archives:
        print("No encrypted backups found yet.")
        return 0

    print(f"Encrypted backups in {BACKUP_DIR}:")
    for name in archives:
        path = os.path.join(BACKUP_DIR, name)
        size_mb = os.path.getsize(path) / (1024 * 1024)
        header = "ok" if looks_encrypted(path) else "NOT an encrypted backup"
        print(f"  {name}  {size_mb:.2f} MB  ({header})")
    return 0


def _verify_zip(path: str) -> None:
    """Raise BackupCryptoError if the decrypted file is not a complete zip."""
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise BackupCryptoError(f"The zip is damaged at {bad}.")
            names = set(zf.namelist())
    except zipfile.BadZipFile as exc:
        raise BackupCryptoError("Decrypted data is not a valid zip file.") from exc

    if "cybertob.db" not in names:
        raise BackupCryptoError(
            "The zip does not contain cybertob.db — it may not be a Cybertob backup."
        )


def _default_output(archive: str) -> str:
    name = os.path.basename(archive)
    if name.endswith(".enc"):
        name = name[: -len(".enc")]
    return os.path.join(RESTORE_DIR, name)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Decrypt a Cybertob nightly backup (.zip.enc).",
    )
    parser.add_argument(
        "archive",
        nargs="?",
        help="Path to a cybertob_backup_*.zip.enc file.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List encrypted backups and the configured key fingerprint.",
    )
    parser.add_argument(
        "--out",
        help="Where to write the decrypted .zip (default: backups/restored/).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the output file if it already exists.",
    )
    args = parser.parse_args()

    if args.list:
        return _list_backups()

    if not args.archive:
        parser.print_help()
        return 1

    if not BACKUP_ENCRYPTION_KEY:
        return _fail(
            "BACKUP_ENCRYPTION_KEY is not set in .env — cannot decrypt."
        )

    archive = os.path.abspath(args.archive)
    if not os.path.isfile(archive):
        return _fail(f"No such file: {archive}")
    if not looks_encrypted(archive):
        return _fail(
            "That file does not start with the Cybertob encrypted-backup "
            "header. Plain .zip files do not need this helper."
        )

    output = os.path.abspath(args.out) if args.out else _default_output(archive)
    if os.path.exists(output) and not args.force:
        return _fail(
            f"{output} already exists. Pass --force to overwrite it, or use "
            "--out to choose another path."
        )

    os.makedirs(os.path.dirname(output), exist_ok=True)

    started = datetime.now()
    try:
        chunks = decrypt_file(archive, output, BACKUP_ENCRYPTION_KEY)
        _verify_zip(output)
    except BackupCryptoError as exc:
        return _fail(str(exc))

    seconds = (datetime.now() - started).total_seconds()
    size_mb = os.path.getsize(output) / (1024 * 1024)
    print(f"Decrypted {os.path.basename(archive)} -> {output}")
    print(f"  {size_mb:.2f} MB, {chunks} chunk(s), verified zip, {seconds:.1f}s")
    print("  The decrypted file is PLAINTEXT. Delete it once you are done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
