# 🧠 FILE STORAGE ACCESS
#
# Database access for uploaded files' extracted text — separate from
# routes/upload.py's file metadata (filenames, sizes) so this can be
# imported by Brain without pulling in FastAPI route dependencies.

from backend.core.db import get_connection


def save_extraction(upload_id: int, text, status: str):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO file_contents (upload_id, extracted_text, extraction_status)
        VALUES (?, ?, ?)
        ON CONFLICT(upload_id) DO UPDATE SET
            extracted_text = excluded.extracted_text,
            extraction_status = excluded.extraction_status
        """,
        (upload_id, text, status),
    )
    conn.commit()
    conn.close()


def get_extraction_status(upload_id: int):
    """Returns (text_or_none, status) for an upload, or (None, None) if
    this upload was never processed at all (shouldn't normally happen)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT extracted_text, extraction_status FROM file_contents WHERE upload_id = ?",
        (upload_id,),
    )
    row = cursor.fetchone()
    conn.close()
    return row if row else (None, None)


def get_user_uploads(username: str):
    """Returns [(upload_id, original_filename), ...] for a user — used
    by Brain to detect when a chat message references one of their
    uploaded files by name."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, original_filename FROM uploads WHERE username = ? ORDER BY id DESC",
        (username,),
    )
    rows = cursor.fetchall()
    conn.close()
    return rows