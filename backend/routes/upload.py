# 🧠 FILE UPLOAD
#
# Files are stored securely AND, as of this update, have their text
# extracted immediately on upload (see core/file_extraction.py) — this
# is what lets Cybertob actually answer questions about a file's
# content, not just store it. Extraction happens once here rather than
# on every question, so answering is fast and extraction failures are
# visible immediately instead of surfacing confusingly later in chat.
#
# ── Tier 1 hardening ───────────────────────────────────────────────────
#
# The old code did `contents = file.file.read()` and only checked the
# size AFTER the whole body was already in RAM. A client that ignored
# Content-Length (or simply sent a huge file) could make the server hold
# an arbitrarily large object in memory before the check ran. Reads are
# now chunked and stop the moment the cap is crossed.

import os
import uuid

from fastapi import APIRouter, Header, HTTPException, UploadFile, File, Request
from fastapi.responses import FileResponse

from backend.core.client_ip import get_client_ip
from backend.core.auth import verify_token
from backend.core.db import get_connection
from backend.core.config import (
    MAX_UPLOAD_MB,
    MAX_UPLOAD_FILENAME_LENGTH,
    MAX_UPLOADS_PER_USER,
    ALLOWED_UPLOAD_EXTENSIONS,
    UPLOAD_DIR,
)
from backend.core.logger import log
from backend.core.file_extraction import extract_text
from backend.core.file_store import save_extraction
from backend.core.rate_limiter import (
    check_upload_rate_limit,
    check_upload_list_rate_limit,
    check_upload_download_rate_limit,
    check_upload_delete_rate_limit,
)
from backend.core.audit import (
    audit_upload_create,
    audit_upload_delete,
    audit_upload_access,
)

router = APIRouter()

_MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# 1MB chunks: memory use stays flat even if a client sends gigabytes,
# and the cap is enforced between chunks rather than after the fact.
_READ_CHUNK_BYTES = 1024 * 1024


def _authenticate(authorization: str):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing token")
    try:
        token = authorization.split(" ")[1]
    except IndexError:
        raise HTTPException(status_code=401, detail="Invalid token format")
    user_id = verify_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user_id


def _check_upload_rate_limit(user_id: str):
    """Check upload rate limit and raise if exceeded."""
    if not check_upload_rate_limit(user_id):
        raise HTTPException(
            status_code=429,
            detail="Too many uploads. Please wait before uploading more files.",
        )


def _check_upload_list_rate_limit(user_id: str):
    """Check upload list rate limit and raise if exceeded."""
    if not check_upload_list_rate_limit(user_id):
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please wait before listing files again.",
        )


def _check_upload_download_rate_limit(user_id: str):
    """Check upload download rate limit and raise if exceeded."""
    if not check_upload_download_rate_limit(user_id):
        raise HTTPException(
            status_code=429,
            detail="Too many downloads. Please wait before downloading more files.",
        )


def _check_upload_delete_rate_limit(user_id: str):
    """Check upload delete rate limit and raise if exceeded."""
    if not check_upload_delete_rate_limit(user_id):
        raise HTTPException(
            status_code=429,
            detail="Too many delete requests. Please wait before deleting more files.",
        )


def _clean_filename(raw: str) -> str:
    """Return a safe display/storage filename or raise a clear 400.

    Control characters are stripped so a crafted filename cannot inject
    newlines into logs or audit rows. The length cap keeps one request
    from bloating the database; the file itself is stored under a random
    UUID, so this name is metadata only.
    """
    name = (raw or "").strip()
    name = "".join(ch for ch in name if ch.isprintable())
    if not name:
        raise HTTPException(status_code=400, detail="File name is missing.")
    if len(name) > MAX_UPLOAD_FILENAME_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"File name is too long. Maximum is {MAX_UPLOAD_FILENAME_LENGTH} characters.",
        )
    return name


def _read_limited(upload: UploadFile) -> bytes:
    """Read an upload in chunks and stop as soon as the cap is exceeded."""
    buffer = bytearray()
    while True:
        chunk = upload.file.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > _MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File too large. Maximum size is {MAX_UPLOAD_MB}MB.",
            )
    return bytes(buffer)


@router.post("/upload")
def upload_file(request: Request, authorization: str = Header(None), file: UploadFile = File(...)):
    user_id = _authenticate(authorization)
    ip = get_client_ip(request)
    _check_upload_rate_limit(user_id)

    filename = _clean_filename(file.filename)

    # ── Extension allow-list ──
    # We check the extension AND the actual filename structure — never
    # trust the client-provided Content-Type header alone, it's easy to
    # fake.
    _, ext = os.path.splitext(filename)
    ext = ext.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File type not allowed. Accepted types: {', '.join(ALLOWED_UPLOAD_EXTENSIONS)}",
        )

    # A per-account count cap protects the laptop's disk. It is checked
    # before the bytes are read, so a rejected upload costs nothing.
    if MAX_UPLOADS_PER_USER > 0:
        conn = get_connection()
        try:
            stored = conn.execute(
                "SELECT COUNT(*) FROM uploads WHERE username = ?", (user_id,)
            ).fetchone()[0]
        finally:
            conn.close()
        if int(stored or 0) >= MAX_UPLOADS_PER_USER:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"You have reached the limit of {MAX_UPLOADS_PER_USER} "
                    "stored files. Delete a file before uploading another."
                ),
                headers={"X-Upload-Limit": str(MAX_UPLOADS_PER_USER)},
            )

    # ── Size limit (chunked, enforced while reading) ──
    contents = _read_limited(file)

    # ── Safe storage path ──
    # We NEVER use the user-supplied filename directly on disk — that
    # opens the door to path traversal attacks (e.g. a filename like
    # "../../etc/passwd"). Instead we generate a random UUID filename
    # and keep the original name only as metadata in the database.
    user_dir = os.path.join(UPLOAD_DIR, user_id)
    os.makedirs(user_dir, exist_ok=True)

    stored_filename = f"{uuid.uuid4().hex}{ext}"
    stored_path = os.path.join(user_dir, stored_filename)

    with open(stored_path, "wb") as f:
        f.write(contents)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO uploads (username, original_filename, stored_filename, size_bytes)
           VALUES (?, ?, ?, ?)""",
        (user_id, filename, stored_filename, len(contents)),
    )
    upload_id = cursor.lastrowid
    conn.commit()
    conn.close()

    log(f"File uploaded by {user_id}: {filename} ({len(contents)} bytes)")

    # Audit log: record file upload
    audit_upload_create(user_id, ip, filename, len(contents))

    # Extract text now, once, rather than re-parsing the file every time
    # someone asks about it in chat.
    extracted_text, extraction_status = extract_text(stored_path, ext)
    save_extraction(upload_id, extracted_text, extraction_status)

    if extraction_status == "unsupported":
        readable_note = "This file type isn't readable by Cybertob yet (only text, PDF, and Word documents are)."
    elif extraction_status == "failed":
        readable_note = "Cybertob couldn't read this file's content — it may be corrupted."
    elif extraction_status == "empty":
        readable_note = "This file appears to be empty — nothing to read."
    elif extraction_status == "too_large":
        readable_note = (
            "This file is very large — Cybertob read only the first part of it, "
            "so answers may be incomplete."
        )
    else:
        readable_note = "Cybertob can now answer questions about this file — just mention its filename in chat."

    return {
        "upload_id": upload_id,
        "filename": filename,
        "size_bytes": len(contents),
        # "too_large" still stores the truncated text, so the file is
        # partly readable. Only statuses with no text at all are not.
        "readable": bool(extracted_text),
        "note": readable_note,
    }


@router.get("/uploads")
def list_uploads(request: Request, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    ip = get_client_ip(request)
    _check_upload_list_rate_limit(user_id)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """SELECT id, original_filename, size_bytes, uploaded_at
           FROM uploads WHERE username = ? ORDER BY id DESC""",
        (user_id,),
    )
    rows = cursor.fetchall()
    conn.close()

    return [
        {"upload_id": r[0], "filename": r[1], "size_bytes": r[2], "uploaded_at": r[3]}
        for r in rows
    ]


@router.get("/uploads/{upload_id}")
def download_upload(upload_id: int, request: Request, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    ip = get_client_ip(request)
    _check_upload_download_rate_limit(user_id)

    conn = get_connection()
    cursor = conn.cursor()
    # The WHERE clause checks username too — this is what stops user A
    # from downloading user B's file just by guessing an upload_id.
    cursor.execute(
        """SELECT original_filename, stored_filename FROM uploads
           WHERE id = ? AND username = ?""",
        (upload_id, user_id),
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="File not found")

    original_filename, stored_filename = row
    stored_path = os.path.join(UPLOAD_DIR, user_id, stored_filename)

    if not os.path.exists(stored_path):
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Audit log: record file access
    audit_upload_access(user_id, ip, upload_id)

    return FileResponse(stored_path, filename=original_filename)


@router.delete("/uploads/{upload_id}")
def delete_upload(upload_id: int, request: Request, authorization: str = Header(None)):
    user_id = _authenticate(authorization)
    ip = get_client_ip(request)
    _check_upload_delete_rate_limit(user_id)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT stored_filename FROM uploads WHERE id = ? AND username = ?",
        (upload_id, user_id),
    )
    row = cursor.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="File not found")

    stored_path = os.path.join(UPLOAD_DIR, user_id, row[0])
    if os.path.exists(stored_path):
        os.remove(stored_path)

    # file_contents references uploads.id via a foreign key, so it must
    # be deleted FIRST — deleting the parent row while a child still
    # points at it violates the foreign key constraint.
    cursor.execute("DELETE FROM file_contents WHERE upload_id = ?", (upload_id,))
    cursor.execute("DELETE FROM uploads WHERE id = ? AND username = ?", (upload_id, user_id))
    conn.commit()
    conn.close()

    # Audit log: record file deletion
    audit_upload_delete(user_id, ip, upload_id)

    return {"message": "File deleted"}
