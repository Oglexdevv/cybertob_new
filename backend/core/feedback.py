"""Opt-in per-user answer feedback.

Feedback is product-quality data only. It is never sent to a model provider
and never used to train or fine-tune a model. Every query is owner-scoped;
account deletion and the GDPR export use the same helpers.
"""

from backend.core.db import get_connection


def _feedback_dict(row) -> dict:
    return {
        "message_id": row[0],
        "conversation_id": row[1],
        "rating": row[2],
        "note": row[3] or "",
        "consent": bool(row[4]),
        "created_at": row[5],
        "updated_at": row[6],
    }


def save_feedback(
    user_id: str,
    message_id: int,
    rating: int,
    note: str = "",
    consent: bool = False,
):
    """Create/update feedback for an assistant message owned by the user."""
    if rating not in (-1, 1) or not consent:
        return None
    clean_note = (note or "").strip()[:1000]
    conn = get_connection()
    try:
        owner = conn.execute(
            """
            SELECT id FROM conversations
            WHERE id = ? AND username = ? AND role = 'assistant'
            """,
            (message_id, user_id),
        ).fetchone()
        if not owner:
            return None
        conn.execute(
            """
            INSERT INTO message_feedback (
                message_id, username, rating, note, consent, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 1, datetime('now'), datetime('now'))
            ON CONFLICT(message_id) DO UPDATE SET
                rating = excluded.rating,
                note = excluded.note,
                consent = 1,
                updated_at = datetime('now')
            """,
            (message_id, user_id, rating, clean_note),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT f.message_id, c.conversation_id, f.rating, f.note,
                   f.consent, f.created_at, f.updated_at
            FROM message_feedback f
            JOIN conversations c ON c.id = f.message_id
            WHERE f.message_id = ? AND f.username = ?
            """,
            (message_id, user_id),
        ).fetchone()
        return _feedback_dict(row) if row else None
    finally:
        conn.close()


def delete_feedback(user_id: str, message_id: int) -> bool:
    conn = get_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM message_feedback WHERE message_id = ? AND username = ?",
            (message_id, user_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def list_feedback(user_id: str, message_ids=None) -> list:
    ids = [int(value) for value in (message_ids or []) if int(value) > 0]
    conn = get_connection()
    try:
        sql = """
            SELECT f.message_id, c.conversation_id, f.rating, f.note,
                   f.consent, f.created_at, f.updated_at
            FROM message_feedback f
            JOIN conversations c ON c.id = f.message_id
            WHERE f.username = ? AND c.username = ?
        """
        params = [user_id, user_id]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            sql += f" AND f.message_id IN ({placeholders})"
            params.extend(ids)
        sql += " ORDER BY f.updated_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [_feedback_dict(row) for row in rows]
    finally:
        conn.close()


def delete_feedback_for_conversation(user_id: str, conversation_id: int) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            DELETE FROM message_feedback
            WHERE username = ? AND message_id IN (
                SELECT id FROM conversations
                WHERE username = ? AND conversation_id = ?
            )
            """,
            (user_id, user_id, conversation_id),
        )
        conn.commit()
    finally:
        conn.close()


def delete_feedback_for_user(user_id: str) -> None:
    conn = get_connection()
    try:
        conn.execute("DELETE FROM message_feedback WHERE username = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()
