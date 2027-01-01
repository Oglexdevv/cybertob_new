# 🧠 ENCRYPTED BACKUP CRYPTO
#
# The nightly backup contains the whole database (conversations, memories,
# password hashes), every uploaded file, and the Chroma vector store. It
# used to be a plain .zip, so any copy of that file — cloud sync, USB
# stick, a stolen drive image — exposed everything in readable form.
#
# This module encrypts a backup with AES-256-GCM in 1MB chunks so even a
# multi-gigabyte backup never has to be held in memory. Each chunk is
# authenticated with its index, and a final authenticated record seals the
# total chunk count, so a truncated or reordered file is rejected rather
# than silently restored. Output is written to a temp file and renamed only
# after the whole operation succeeds, so a failed run can never leave a
# half-written archive or destroy an existing one.
#
# Honest limitation: the key lives in .env on this machine. That protects
# copies of the backup, not someone who already has full access to the
# running laptop (BitLocker covers that case). Keep a copy of the key in
# a password manager — without it the backups cannot be restored.

import base64
import hashlib
import os
import struct
import tempfile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"CYBERTOB-BACKUP-AESGCM-1\n"
CHUNK_SIZE = 1024 * 1024
_END_SENTINEL = 0xFFFFFFFF
_KEY_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16


class BackupCryptoError(Exception):
    """A backup could not be encrypted/decrypted (bad key, corruption)."""


def generate_key() -> str:
    """Return a fresh URL-safe base64 32-byte key (for .env)."""
    return base64.urlsafe_b64encode(os.urandom(_KEY_BYTES)).decode("ascii")


def _decode_key(key_b64: str) -> bytes:
    if not key_b64 or not key_b64.strip():
        raise BackupCryptoError(
            "BACKUP_ENCRYPTION_KEY is not set in .env. Refusing to create or "
            "read a backup without it."
        )
    try:
        raw = base64.urlsafe_b64decode(key_b64.strip().encode("ascii"))
    except Exception as exc:
        raise BackupCryptoError(
            "BACKUP_ENCRYPTION_KEY is not valid base64."
        ) from exc
    if len(raw) != _KEY_BYTES:
        raise BackupCryptoError(
            "BACKUP_ENCRYPTION_KEY must decode to exactly 32 bytes."
        )
    return raw


def key_fingerprint(key_b64: str) -> str:
    """Short, non-secret identifier so the owner can tell keys apart."""
    raw = _decode_key(key_b64)
    return hashlib.sha256(raw).hexdigest()[:12]


def _temp_sibling(path: str) -> str:
    """Create a uniquely named temp file next to `path` (same disk)."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp_path = tempfile.mkstemp(
        prefix=".cybertob_tmp_", suffix=".part", dir=directory
    )
    os.close(fd)
    return temp_path


def _remove_quietly(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def encrypt_file(src_path: str, dst_path: str, key_b64: str) -> int:
    """Encrypt src_path into dst_path. Returns the number of chunks.

    The destination appears only once it is complete and authenticated.
    """
    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        raise BackupCryptoError("Source and destination must be different files.")

    aes = AESGCM(_decode_key(key_b64))
    chunk_index = 0
    temp_path = _temp_sibling(dst_path)

    try:
        with open(src_path, "rb") as src, open(temp_path, "wb") as dst:
            dst.write(MAGIC)
            while True:
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                nonce = os.urandom(_NONCE_BYTES)
                aad = MAGIC + struct.pack(">Q", chunk_index)
                ciphertext = aes.encrypt(nonce, chunk, aad)
                dst.write(struct.pack(">I", len(ciphertext)))
                dst.write(nonce)
                dst.write(ciphertext)
                chunk_index += 1

            # Final record: authenticates the chunk count, so a file that was
            # cut short (or had chunks removed) cannot pass as complete.
            nonce = os.urandom(_NONCE_BYTES)
            final_ct = aes.encrypt(
                nonce, struct.pack(">Q", chunk_index), MAGIC + b"END"
            )
            dst.write(struct.pack(">I", _END_SENTINEL))
            dst.write(nonce)
            dst.write(final_ct)

        os.replace(temp_path, dst_path)
    except Exception:
        _remove_quietly(temp_path)
        raise

    return chunk_index


def decrypt_file(src_path: str, dst_path: str, key_b64: str) -> int:
    """Decrypt src_path into dst_path. Returns the number of chunks.

    Raises BackupCryptoError for a wrong key, corruption, or truncation.
    Nothing is written to dst_path unless the entire archive authenticates.
    """
    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        raise BackupCryptoError("Source and destination must be different files.")

    aes = AESGCM(_decode_key(key_b64))
    chunk_index = 0
    temp_path = _temp_sibling(dst_path)

    try:
        with open(src_path, "rb") as src, open(temp_path, "wb") as dst:
            if src.read(len(MAGIC)) != MAGIC:
                raise BackupCryptoError(
                    "This is not a Cybertob encrypted backup (bad header)."
                )

            while True:
                raw_length = src.read(4)
                if len(raw_length) != 4:
                    raise BackupCryptoError("Backup is truncated (no end marker).")
                length = struct.unpack(">I", raw_length)[0]

                if length == _END_SENTINEL:
                    nonce = src.read(_NONCE_BYTES)
                    final_ct = src.read(8 + _TAG_BYTES)
                    if len(nonce) != _NONCE_BYTES or len(final_ct) != 8 + _TAG_BYTES:
                        raise BackupCryptoError("Backup is truncated (bad end marker).")
                    if src.read(1):
                        raise BackupCryptoError("Unexpected data after the end marker.")
                    total_chunks = struct.unpack(
                        ">Q", aes.decrypt(nonce, final_ct, MAGIC + b"END")
                    )[0]
                    if total_chunks != chunk_index:
                        raise BackupCryptoError("Backup is incomplete (chunk count mismatch).")
                    break

                max_ciphertext = CHUNK_SIZE + _TAG_BYTES
                if length < _TAG_BYTES or length > max_ciphertext:
                    raise BackupCryptoError("Backup contains an invalid record size.")

                nonce = src.read(_NONCE_BYTES)
                ciphertext = src.read(length)
                if len(nonce) != _NONCE_BYTES or len(ciphertext) != length:
                    raise BackupCryptoError("Backup is truncated (incomplete chunk).")

                plaintext = aes.decrypt(
                    nonce, ciphertext, MAGIC + struct.pack(">Q", chunk_index)
                )
                dst.write(plaintext)
                chunk_index += 1

        os.replace(temp_path, dst_path)

    except BackupCryptoError:
        _remove_quietly(temp_path)
        raise
    except Exception as exc:
        _remove_quietly(temp_path)
        raise BackupCryptoError(
            "Wrong BACKUP_ENCRYPTION_KEY, or the backup is corrupted."
        ) from exc

    return chunk_index


def looks_encrypted(path: str) -> bool:
    """True if the file starts with the Cybertob encrypted-backup header."""
    try:
        with open(path, "rb") as handle:
            return handle.read(len(MAGIC)) == MAGIC
    except OSError:
        return False
