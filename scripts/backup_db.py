# 🧠 FULL BACKUP SCRIPT — database, uploaded files, AND vector database
#
# Creates a single timestamped archive containing:
#   - cybertob.db (SQLite database with all metadata, memory, conversations)
#   - uploads/ (all actual uploaded files with per-user folder structure)
#   - chroma/ (ChromaDB vector database with semantic embeddings)
#
# Earlier versions only backed up the database and uploads — but the
# vector database (ChromaDB) stores long-term semantic memory that is
# critical for the AI's contextual awareness. Losing it would mean
# losing all learned semantic associations between conversations.
#
# ── Consistency (Tier 3) ───────────────────────────────────────────────
#
# The old code copied the live SQLite file into the zip with zf.write().
# If a chat, login or quota update happened during that copy, the archive
# could contain a torn database. The snapshot is now taken through
# sqlite3.Connection.backup(), which reads a transactionally consistent
# image even while the server is running. Uploads and Chroma files are
# still copied directly; the app never rewrites an existing upload, so
# those are stable.
#
# ── Encryption (Tier 2) ────────────────────────────────────────────────
#
# The archive used to be a plain .zip, so any copied backup exposed every
# conversation, memory and uploaded file. The zip is now built in a
# temporary file and immediately encrypted to .zip.enc with AES-256-GCM
# (see backend/core/backup_crypto.py); the plaintext temp file is deleted
# in a finally block. If BACKUP_ENCRYPTION_KEY is missing the script
# refuses to run rather than quietly writing plaintext.
#
# Existing plaintext .zip backups are encrypted and removed on the next
# run, so the upgrade does not leave readable copies behind.
#
# Run manually anytime, or let the Windows Task Scheduler task
# "Cybertob Database Backup" run it daily at 06:00. Progress and errors
# are appended to backups/backup.log (pythonw has no console).

import os
import sqlite3
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, ".."))
sys.path.insert(0, _PROJECT_ROOT)

from backend.core.backup_crypto import BackupCryptoError, encrypt_file, key_fingerprint
from backend.core.config import BACKUP_ENCRYPTION_KEY

KEEP_DAYS = 14

BACKUP_DIR = os.path.join(_PROJECT_ROOT, "backups")
DB_PATH = os.path.join(_PROJECT_ROOT, "backend", "data", "cybertob.db")
UPLOADS_DIR = os.path.join(_PROJECT_ROOT, "backend", "data", "uploads")
CHROMA_DIR = os.path.join(_PROJECT_ROOT, "backend", "data", "chroma")
BACKUP_LOG = os.path.join(BACKUP_DIR, "backup.log")


def _log(message: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {message}"
    print(line)
    try:
        with open(BACKUP_LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _snapshot_database(source_path: str, destination_path: str) -> None:
    """Write a transactionally consistent copy of a SQLite database.

    The online backup API reads a stable snapshot even while the live
    server keeps writing. A 30-second busy timeout is generous for a
    single-user laptop; if the database is genuinely stuck, failing the
    backup is safer than archiving a half-written file.
    """
    source = sqlite3.connect(source_path, timeout=30)
    try:
        destination = sqlite3.connect(destination_path, timeout=30)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()


def _create_zip(destination: str) -> None:
    # Snapshot the database first. The snapshot is plaintext, so it lives
    # only inside this function and is removed in the finally block.
    temp_fd, snapshot_path = tempfile.mkstemp(
        prefix=".cybertob_db_", suffix=".db", dir=BACKUP_DIR
    )
    os.close(temp_fd)
    try:
        _snapshot_database(DB_PATH, snapshot_path)

        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as zf:
            # The consistent database snapshot — metadata, memory,
            # conversations and each upload's extracted text.
            zf.write(snapshot_path, arcname="cybertob.db")

            # Every actual uploaded file, preserving the same folder
            # structure (per-user subfolders) so restoring is a straight
            # copy-back, not a manual reconstruction.
            if os.path.exists(UPLOADS_DIR):
                for root, _dirs, files in os.walk(UPLOADS_DIR):
                    for filename in files:
                        full_path = os.path.join(root, filename)
                        rel_path = os.path.relpath(
                            full_path, os.path.join(UPLOADS_DIR, "..")
                        )
                        zf.write(full_path, arcname=rel_path)

            # ChromaDB vector database — stores semantic embeddings for
            # long-term memory and conversation context retrieval.
            if os.path.exists(CHROMA_DIR):
                for root, _dirs, files in os.walk(CHROMA_DIR):
                    for filename in files:
                        full_path = os.path.join(root, filename)
                        rel_path = os.path.relpath(
                            full_path, os.path.join(CHROMA_DIR, "..")
                        )
                        zf.write(full_path, arcname=rel_path)
    finally:
        try:
            if os.path.exists(snapshot_path):
                os.remove(snapshot_path)
        except OSError:
            pass


def _cleanup_stale_temp_files() -> None:
    """Remove plaintext zips/databases left behind by a crashed previous run."""
    cutoff = time.time() - 3600
    try:
        entries = os.listdir(BACKUP_DIR)
    except OSError:
        return
    for name in entries:
        if not (
            (name.startswith(".cybertob_tmp_") and name.endswith(".zip"))
            or (name.startswith(".cybertob_db_") and name.endswith(".db"))
        ):
            continue
        path = os.path.join(BACKUP_DIR, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                _log(f"Removed stale plaintext temp file {name}")
        except OSError:
            pass


def _migrate_plaintext_backups() -> None:
    """Encrypt any old .zip/.db artifacts, then delete the plaintext copy."""
    try:
        entries = os.listdir(BACKUP_DIR)
    except OSError:
        return

    for name in entries:
        if not name.startswith("cybertob_"):
            continue
        if not (name.endswith(".zip") or name.endswith(".db")):
            continue

        source = os.path.join(BACKUP_DIR, name)
        destination = source + ".enc"

        try:
            if os.path.exists(destination):
                # A previous migration already produced the encrypted copy.
                os.remove(source)
                _log(f"Removed plaintext duplicate {name} (encrypted copy exists)")
                continue

            encrypt_file(source, destination, BACKUP_ENCRYPTION_KEY)
            os.remove(source)
            _log(f"Encrypted existing plaintext backup {name}")
        except (OSError, BackupCryptoError) as exc:
            # Never delete the only copy if encryption failed.
            _log(f"ERROR: could not encrypt {name}: {exc}")


def backup() -> int:
    if not BACKUP_ENCRYPTION_KEY:
        _log(
            "ERROR: BACKUP_ENCRYPTION_KEY is not set in .env — refusing to "
            "create a plaintext backup."
        )
        return 1

    if not os.path.exists(DB_PATH):
        _log(f"No database found at {DB_PATH} — nothing to back up yet.")
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    _cleanup_stale_temp_files()
    _migrate_plaintext_backups()

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    final_path = os.path.join(BACKUP_DIR, f"cybertob_backup_{timestamp}.zip.enc")

    temp_fd, temp_path = tempfile.mkstemp(
        prefix=".cybertob_tmp_", suffix=".zip", dir=BACKUP_DIR
    )
    os.close(temp_fd)

    try:
        _create_zip(temp_path)
        chunks = encrypt_file(temp_path, final_path, BACKUP_ENCRYPTION_KEY)
        size_mb = os.path.getsize(final_path) / (1024 * 1024)
        _log(
            f"Created encrypted backup {os.path.basename(final_path)} "
            f"({size_mb:.2f} MB, {chunks} chunk(s), key {key_fingerprint(BACKUP_ENCRYPTION_KEY)})"
        )
    except Exception as exc:
        # A partial .enc must not look like a usable backup.
        try:
            if os.path.exists(final_path):
                os.remove(final_path)
        except OSError:
            pass
        _log(f"ERROR: backup failed: {exc}")
        return 1
    finally:
        # This is the only plaintext copy — never leave it behind.
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass

    _cleanup_old_backups()
    return 0


def _cleanup_old_backups() -> None:
    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    removed = 0

    for filename in os.listdir(BACKUP_DIR):
        # Clean up encrypted archives, legacy plaintext zips and older
        # plaintext .db snapshots. The previous pattern only matched
        # "cybertob_backup_*.zip", so an old "cybertob_..._..db" file with
        # real user data was never removed and sat in the folder forever.
        if not filename.startswith("cybertob_"):
            continue
        if not (
            filename.endswith(".zip")
            or filename.endswith(".zip.enc")
            or filename.endswith(".db")
            or filename.endswith(".db.enc")
        ):
            continue
        filepath = os.path.join(BACKUP_DIR, filename)
        file_mtime = datetime.fromtimestamp(os.path.getmtime(filepath))
        if file_mtime < cutoff:
            os.remove(filepath)
            removed += 1

    if removed:
        _log(f"Removed {removed} backup(s) older than {KEEP_DAYS} days.")


if __name__ == "__main__":
    sys.exit(backup())
