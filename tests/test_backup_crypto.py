# 🧠 Encrypted-backup regression tests (Tier 2)
#
# Nightly backups used to be plain .zip files containing the database
# (conversations, memories, password hashes), uploads and Chroma. Anyone
# with a copy of that file could read everything. These tests lock in:
#   1. AES-256-GCM roundtrip, including multi-chunk files.
#   2. A wrong key, truncation or tampering is rejected — never restored.
#   3. A failed decrypt does not destroy an existing destination file.
#   4. The backup script refuses to run without a key (no plaintext zips).
#   5. The backup script encrypts, deletes the plaintext temp file, and
#      migrates an old plaintext backup instead of leaving it readable.

import importlib.util
import os
import sqlite3
import zipfile

import pytest

import backend.core.backup_crypto as backup_crypto
from backend.core.backup_crypto import (
    BackupCryptoError,
    decrypt_file,
    encrypt_file,
    generate_key,
    key_fingerprint,
    looks_encrypted,
)

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_BACKUP_SCRIPT = os.path.join(_PROJECT_ROOT, "scripts", "backup_db.py")
_TEST_KEY = os.environ["BACKUP_ENCRYPTION_KEY"]


def _load_backup_script():
    spec = importlib.util.spec_from_file_location("backup_db_under_test", _BACKUP_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── Crypto primitives ───────────────────────────────────────────────────

def test_roundtrip_single_chunk(tmp_path):
    source = tmp_path / "plain.bin"
    source.write_bytes(b"cybertob backup payload")
    encrypted = tmp_path / "plain.bin.enc"
    restored = tmp_path / "restored.bin"

    chunks = encrypt_file(str(source), str(encrypted), _TEST_KEY)
    assert chunks == 1
    assert looks_encrypted(str(encrypted))
    assert encrypted.read_bytes() != source.read_bytes()
    assert b"cybertob backup payload" not in encrypted.read_bytes()

    assert decrypt_file(str(encrypted), str(restored), _TEST_KEY) == 1
    assert restored.read_bytes() == source.read_bytes()


def test_roundtrip_multi_chunk(tmp_path, monkeypatch):
    # Shrink the chunk size so a small file exercises the chunk loop,
    # the per-chunk index AAD, and the final authenticated end record.
    monkeypatch.setattr(backup_crypto, "CHUNK_SIZE", 1024)

    payload = bytes(range(256)) * 12  # 3072 bytes -> 3 chunks
    source = tmp_path / "big.bin"
    source.write_bytes(payload)
    encrypted = tmp_path / "big.bin.enc"
    restored = tmp_path / "big.bin.out"

    assert encrypt_file(str(source), str(encrypted), _TEST_KEY) == 3
    assert decrypt_file(str(encrypted), str(restored), _TEST_KEY) == 3
    assert restored.read_bytes() == payload


def test_empty_file_roundtrip(tmp_path):
    source = tmp_path / "empty.bin"
    source.write_bytes(b"")
    encrypted = tmp_path / "empty.bin.enc"
    restored = tmp_path / "empty.bin.out"

    assert encrypt_file(str(source), str(encrypted), _TEST_KEY) == 0
    assert decrypt_file(str(encrypted), str(restored), _TEST_KEY) == 0
    assert restored.read_bytes() == b""


def test_wrong_key_is_rejected(tmp_path):
    source = tmp_path / "secret.bin"
    source.write_bytes(b"do not leak this")
    encrypted = tmp_path / "secret.bin.enc"
    encrypt_file(str(source), str(encrypted), _TEST_KEY)

    wrong_key = generate_key()
    restored = tmp_path / "secret.bin.out"
    with pytest.raises(BackupCryptoError):
        decrypt_file(str(encrypted), str(restored), wrong_key)

    assert not restored.exists()


def test_failed_decrypt_does_not_destroy_existing_file(tmp_path):
    source = tmp_path / "secret.bin"
    source.write_bytes(b"do not leak this")
    encrypted = tmp_path / "secret.bin.enc"
    encrypt_file(str(source), str(encrypted), _TEST_KEY)

    existing = tmp_path / "important.txt"
    existing.write_bytes(b"keep me")

    with pytest.raises(BackupCryptoError):
        decrypt_file(str(encrypted), str(existing), generate_key())

    assert existing.read_bytes() == b"keep me"


def test_truncated_archive_is_rejected(tmp_path):
    source = tmp_path / "secret.bin"
    source.write_bytes(b"x" * 5000)
    encrypted = tmp_path / "secret.bin.enc"
    encrypt_file(str(source), str(encrypted), _TEST_KEY)

    # Cut off the final authenticated record (the chunk-count seal).
    data = encrypted.read_bytes()
    encrypted.write_bytes(data[:-7])

    restored = tmp_path / "secret.bin.out"
    with pytest.raises(BackupCryptoError):
        decrypt_file(str(encrypted), str(restored), _TEST_KEY)
    assert not restored.exists()


def test_tampered_chunk_is_rejected(tmp_path):
    source = tmp_path / "secret.bin"
    source.write_bytes(b"x" * 200)
    encrypted = tmp_path / "secret.bin.enc"
    encrypt_file(str(source), str(encrypted), _TEST_KEY)

    data = bytearray(encrypted.read_bytes())
    # MAGIC + 4-byte length + 12-byte nonce, then ciphertext.
    offset = len(backup_crypto.MAGIC) + 4 + 12 + 3
    data[offset] ^= 0xFF
    encrypted.write_bytes(bytes(data))

    restored = tmp_path / "secret.bin.out"
    with pytest.raises(BackupCryptoError):
        decrypt_file(str(encrypted), str(restored), _TEST_KEY)
    assert not restored.exists()


def test_non_backup_file_is_rejected(tmp_path):
    plain = tmp_path / "not-a-backup.zip"
    plain.write_bytes(b"PK\x03\x04 definitely a normal zip")

    restored = tmp_path / "out.bin"
    with pytest.raises(BackupCryptoError):
        decrypt_file(str(plain), str(restored), _TEST_KEY)
    assert not restored.exists()


def test_trailing_data_after_end_marker_is_rejected(tmp_path):
    source = tmp_path / "secret.bin"
    source.write_bytes(b"payload")
    encrypted = tmp_path / "secret.bin.enc"
    encrypt_file(str(source), str(encrypted), _TEST_KEY)

    encrypted.write_bytes(encrypted.read_bytes() + b"appended")

    with pytest.raises(BackupCryptoError):
        decrypt_file(str(encrypted), str(tmp_path / "out.bin"), _TEST_KEY)


def test_invalid_keys_are_rejected(tmp_path):
    source = tmp_path / "x.bin"
    source.write_bytes(b"x")

    for bad_key in ("", "   ", "not-base64!!", "c2hvcnQ="):
        with pytest.raises(BackupCryptoError):
            encrypt_file(str(source), str(tmp_path / "out.enc"), bad_key)


def test_key_fingerprint_is_stable_and_short():
    assert key_fingerprint(_TEST_KEY) == key_fingerprint(_TEST_KEY)
    assert len(key_fingerprint(_TEST_KEY)) == 12
    assert key_fingerprint(_TEST_KEY) != key_fingerprint(generate_key())


# ── The backup script itself ────────────────────────────────────────────

def _prepare_backup_dirs(module, tmp_path, monkeypatch):
    backups = tmp_path / "backups"
    backups.mkdir()
    data = tmp_path / "data"
    (data / "uploads" / "user1").mkdir(parents=True)
    (data / "chroma").mkdir()
    db = data / "cybertob.db"
    # The backup script now snapshots through SQLite's online backup API,
    # so the fixture must be a real database, not a text file with a
    # SQLite-looking header.
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "CREATE TABLE test (id INTEGER PRIMARY KEY, value TEXT)"
        )
        connection.execute("INSERT INTO test (value) VALUES ('backup test')")
        connection.commit()
    finally:
        connection.close()
    (data / "uploads" / "user1" / "note.txt").write_text("hello upload", encoding="utf-8")
    (data / "chroma" / "chunk.bin").write_bytes(b"\x01\x02\x03")

    monkeypatch.setattr(module, "BACKUP_DIR", str(backups))
    monkeypatch.setattr(module, "BACKUP_LOG", str(backups / "backup.log"))
    monkeypatch.setattr(module, "DB_PATH", str(db))
    monkeypatch.setattr(module, "UPLOADS_DIR", str(data / "uploads"))
    monkeypatch.setattr(module, "CHROMA_DIR", str(data / "chroma"))
    monkeypatch.setattr(module, "BACKUP_ENCRYPTION_KEY", _TEST_KEY)
    return backups


def test_backup_script_refuses_without_key(tmp_path, monkeypatch):
    module = _load_backup_script()
    monkeypatch.setattr(module, "BACKUP_ENCRYPTION_KEY", "")
    monkeypatch.setattr(module, "BACKUP_LOG", str(tmp_path / "backup.log"))
    monkeypatch.setattr(module, "BACKUP_DIR", str(tmp_path / "backups"))

    assert module.backup() == 1
    # Nothing was created: no backup dir, no plaintext archive.
    assert not (tmp_path / "backups").exists()
    assert "refusing" in (tmp_path / "backup.log").read_text(encoding="utf-8").lower()


def test_backup_script_encrypts_and_migrates_plaintext(tmp_path, monkeypatch):
    module = _load_backup_script()
    backups = _prepare_backup_dirs(module, tmp_path, monkeypatch)

    legacy = backups / "cybertob_backup_2026-01-01_00-00-00.zip"
    with zipfile.ZipFile(legacy, "w") as zf:
        zf.writestr("cybertob.db", "old plaintext backup")

    assert module.backup() == 0

    names = os.listdir(backups)
    archives = sorted(n for n in names if n.endswith(".zip.enc"))
    assert len(archives) == 2, names  # the migrated one + the new one

    # No plaintext archive and no plaintext temp file survived anywhere.
    assert not [n for n in names if n.endswith(".zip")]
    assert not [n for n in names if n.startswith(".cybertob_tmp_")]

    new_archive = [n for n in archives if n != legacy.name + ".enc"][0]
    restored = tmp_path / "restored.zip"
    decrypt_file(str(backups / new_archive), str(restored), _TEST_KEY)

    with zipfile.ZipFile(restored) as zf:
        contents = set(zf.namelist())
    assert "cybertob.db" in contents
    assert "uploads/user1/note.txt" in contents
    assert "chroma/chunk.bin" in contents

    # The migrated legacy archive must still decrypt with the same key.
    legacy_restored = tmp_path / "legacy.zip"
    decrypt_file(str(backups / (legacy.name + ".enc")), str(legacy_restored), _TEST_KEY)
    with zipfile.ZipFile(legacy_restored) as zf:
        assert "cybertob.db" in zf.namelist()
