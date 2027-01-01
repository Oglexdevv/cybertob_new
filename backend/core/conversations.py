"""Owner-scoped conversation threads and detailed message queries.

The model-facing history helpers stay in core.memory. This module owns the
metadata and richer records needed by the UI and the GDPR export. Every
query includes username: a numeric thread or message ID is never treated
as proof of ownership.
"""

from typing import Optional
import json

from backend.core.db import get_connection

MAX_TITLE_LENGTH = 100
PREVIEW_LENGTH = 160


def _thread_dict(row) -> dict:
    return {
        "id": row[0],
        "title": row[1],
        "is_legacy": bool(row[2]),
        "pinned": bool(row[3]),
        "archived": bool(row[4]),
        "created_at": row[5],
        "updated_at": row[6],
    }


def _message_dict(row) -> dict:
    meta = {}
    if len(row) > 5 and row[5]:
        try:
            meta = json.loads(row[5])
        except (TypeError, ValueError):
            meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return {
        "id": row[0],
        "conversation_id": row[1],
        "role": row[2],
        "content": row[3],
        "created_at": row[4],
        "source": meta.get("source", "chat"),
        "sources": meta.get("sources", []),
        "verification": meta.get("verification"),
        "follow_ups": meta.get("follow_ups", []),
    }


def get_conversation(user_id: str, conversation_id: int) -> Optional[dict]:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT id, title, is_legacy, pinned, archived, created_at, updated_at
            FROM conversation_threads
            WHERE id = ? AND username = ?
            """,
            (conversation_id, user_id),
        ).fetchone()
        return _thread_dict(row) if row else None
    finally:
        conn.close()


def create_conversation(
    user_id: str,
    title: Optional[str] = None,
    is_legacy: bool = False,
) -> dict:
    clean_title = (title or ("Conversation" if is_legacy else "New chat")).strip()
    if not clean_title:
        clean_title = "Conversation" if is_legacy else "New chat"
    clean_title = clean_title[:MAX_TITLE_LENGTH]

    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            INSERT INTO conversation_threads (username, title, is_legacy)
            VALUES (?, ?, ?)
            """,
            (user_id, clean_title, 1 if is_legacy else 0),
        )
        conn.commit()
        conversation_id = cursor.lastrowid
    finally:
        conn.close()
    return get_conversation(user_id, conversation_id)


def ensure_default_conversation(user_id: str) -> dict:
    """Return the stable thread used by old clients that send no thread ID."""
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT id, title, is_legacy, pinned, archived, created_at, updated_at
            FROM conversation_threads
            WHERE username = ?
            ORDER BY is_legacy DESC, id ASC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    if row:
        return get_conversation(user_id, row[0])
    return create_conversation(user_id, title="Conversation", is_legacy=True)


def list_conversations(
    user_id: str, query: str = "", limit: int = 100, include_archived: bool = False
) -> list:
    """List threads, optionally matching a literal title/message substring.

    Pinned threads come first, then by most recently updated. Archived
    threads are hidden unless include_archived is set.
    """
    safe_limit = max(1, min(int(limit), 100))
    clean_query = (query or "").strip()[:100]
    sql = """
        SELECT
            t.id, t.title, t.is_legacy, t.pinned, t.archived,
            t.created_at, t.updated_at,
            COUNT(c.id) AS message_count,
            (
                SELECT latest.message FROM conversations AS latest
                WHERE latest.username = t.username
                  AND latest.conversation_id = t.id
                ORDER BY latest.id DESC LIMIT 1
            ) AS preview
        FROM conversation_threads AS t
        LEFT JOIN conversations AS c
          ON c.username = t.username AND c.conversation_id = t.id
        WHERE t.username = ?
    """
    params = [user_id]
    if not include_archived:
        sql += " AND t.archived = 0"
    if clean_query:
        # instr() gives literal substring semantics: % and _ in a user's
        # search are not SQL wildcards, and all values remain parameters.
        sql += """
          AND (
            instr(lower(t.title), lower(?)) > 0
            OR EXISTS (
                SELECT 1 FROM conversations AS match_message
                WHERE match_message.username = t.username
                  AND match_message.conversation_id = t.id
                  AND instr(lower(match_message.message), lower(?)) > 0
            )
          )
        """
        params.extend([clean_query, clean_query])
    sql += """
        GROUP BY t.id, t.title, t.is_legacy, t.pinned, t.archived,
                 t.created_at, t.updated_at
        ORDER BY t.pinned DESC, t.updated_at DESC, t.id DESC
        LIMIT ?
    """
    params.append(safe_limit)

    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    conversations = []
    for row in rows:
        item = _thread_dict(row[:7])
        item["message_count"] = row[7]
        item["preview"] = (row[8] or "")[:PREVIEW_LENGTH]
        conversations.append(item)
    return conversations


def rename_conversation(user_id: str, conversation_id: int, title: str) -> bool:
    clean_title = (title or "").strip()
    if not clean_title or len(clean_title) > MAX_TITLE_LENGTH:
        raise ValueError("Conversation titles must be 1–100 characters.")

    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE conversation_threads
            SET title = ?, updated_at = datetime('now')
            WHERE id = ? AND username = ?
            """,
            (clean_title, conversation_id, user_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def touch_conversation(
    user_id: str,
    conversation_id: int,
    first_message: Optional[str] = None,
) -> None:
    """Advance ordering and auto-title a new thread from its first message."""
    conn = get_connection()
    try:
        if first_message:
            title = " ".join(first_message.strip().split())[:40]
            if title:
                conn.execute(
                    """
                    UPDATE conversation_threads
                    SET title = ?, updated_at = datetime('now')
                    WHERE id = ? AND username = ? AND title = 'New chat'
                    """,
                    (title, conversation_id, user_id),
                )
        conn.execute(
            """
            UPDATE conversation_threads SET updated_at = datetime('now')
            WHERE id = ? AND username = ?
            """,
            (conversation_id, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_conversation_messages(
    user_id: str,
    conversation_id: int,
    limit: int = 200,
) -> list:
    safe_limit = max(1, min(int(limit), 1000))
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, conversation_id, role, message, created_at, meta_json
            FROM conversations
            WHERE username = ? AND conversation_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, conversation_id, safe_limit),
        ).fetchall()
    finally:
        conn.close()
    rows.reverse()
    return [_message_dict(row) for row in rows]


def get_latest_answer_meta(user_id: str, conversation_id: int) -> dict:
    """Provenance of the newest message, for the non-streaming /chat reply."""
    messages = get_conversation_messages(user_id, conversation_id, limit=1)
    if not messages:
        return {
            "source": "chat",
            "sources": [],
            "verification": None,
            "follow_ups": [],
        }
    latest = messages[-1]
    return {
        "source": latest.get("source", "chat"),
        "sources": latest.get("sources", []),
        "verification": latest.get("verification"),
        "follow_ups": latest.get("follow_ups", []),
    }


def get_conversation_message(
    user_id: str,
    conversation_id: int,
    message_id: int,
) -> Optional[dict]:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT id, conversation_id, role, message, created_at, meta_json
            FROM conversations
            WHERE id = ? AND username = ? AND conversation_id = ?
            """,
            (message_id, user_id, conversation_id),
        ).fetchone()
        return _message_dict(row) if row else None
    finally:
        conn.close()


def get_regeneration_parts(
    user_id: str,
    conversation_id: int,
    user_message_id: int,
) -> Optional[dict]:
    """Return the latest complete exchange, and only for that exact user turn."""
    target = get_conversation_message(user_id, conversation_id, user_message_id)
    if not target or target["role"] != "user":
        return None

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, conversation_id, role, message, created_at, meta_json
            FROM conversations
            WHERE username = ? AND conversation_id = ?
            ORDER BY id DESC LIMIT 2
            """,
            (user_id, conversation_id),
        ).fetchall()
    finally:
        conn.close()

    if len(rows) != 2:
        return None
    assistant = _message_dict(rows[0])
    previous = _message_dict(rows[1])
    if assistant["role"] != "assistant" or previous["id"] != user_message_id:
        return None
    return {"user": target, "assistant": assistant}


def pin_conversation(user_id: str, conversation_id: int, pinned: bool) -> bool:
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE conversation_threads
            SET pinned = ?, updated_at = datetime('now')
            WHERE id = ? AND username = ?
            """,
            (1 if pinned else 0, conversation_id, user_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def archive_conversation(user_id: str, conversation_id: int, archived: bool) -> bool:
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE conversation_threads
            SET archived = ?, updated_at = datetime('now')
            WHERE id = ? AND username = ?
            """,
            (1 if archived else 0, conversation_id, user_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def delete_all_conversations(user_id: str) -> int:
    """Delete every thread (and vector copies) for one account.

    Vector deletion runs first per thread; if any fails the whole operation
    aborts so the caller can retry instead of being told everything was
    removed while semantic memory survived.
    """
    conn = get_connection()
    try:
        thread_ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM conversation_threads WHERE username = ?",
                (user_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    if not thread_ids:
        return 0

    from backend.core.vector_memory import delete_conversation_sync

    for conversation_id in thread_ids:
        conn = get_connection()
        try:
            message_ids = [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM conversations WHERE username = ? AND conversation_id = ?",
                    (user_id, conversation_id),
                ).fetchall()
            ]
        finally:
            conn.close()
        if not delete_conversation_sync(user_id, conversation_id, message_ids):
            raise RuntimeError(
                "The semantic memory copy could not be deleted. Please try again."
            )

    from backend.core.feedback import delete_feedback_for_conversation

    for conversation_id in thread_ids:
        delete_feedback_for_conversation(user_id, conversation_id)

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM conversations WHERE username = ?", (user_id,)
        )
        cursor = conn.execute(
            "DELETE FROM conversation_threads WHERE username = ?", (user_id,)
        )
        conn.commit()
        return cursor.rowcount
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_conversation(user_id: str, conversation_id: int) -> bool:
    """Delete both the SQL thread and its semantic/vector copies.

    Vector deletion runs first. If it fails, the SQL thread remains so the
    caller can retry instead of being told that every copy was removed.
    """
    if not get_conversation(user_id, conversation_id):
        return False

    conn = get_connection()
    try:
        message_ids = [
            row[0]
            for row in conn.execute(
                """
                SELECT id FROM conversations
                WHERE username = ? AND conversation_id = ?
                """,
                (user_id, conversation_id),
            ).fetchall()
        ]
    finally:
        conn.close()

    from backend.core.vector_memory import delete_conversation_sync
    from backend.core.feedback import delete_feedback_for_conversation

    if not delete_conversation_sync(user_id, conversation_id, message_ids):
        raise RuntimeError("The semantic memory copy could not be deleted. Please try again.")

    delete_feedback_for_conversation(user_id, conversation_id)

    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute(
            """
            SELECT 1 FROM conversation_threads WHERE id = ? AND username = ?
            """,
            (conversation_id, user_id),
        ).fetchone()
        if not owner:
            conn.rollback()
            return False
        conn.execute(
            "DELETE FROM conversations WHERE username = ? AND conversation_id = ?",
            (user_id, conversation_id),
        )
        conn.execute(
            "DELETE FROM conversation_threads WHERE id = ? AND username = ?",
            (conversation_id, user_id),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def export_conversation_threads(user_id: str) -> list:
    """Lossless thread/message export with no arbitrary history cap."""
    conn = get_connection()
    try:
        thread_rows = conn.execute(
            """
            SELECT id, title, is_legacy, pinned, archived, created_at, updated_at
            FROM conversation_threads WHERE username = ? ORDER BY id
            """,
            (user_id,),
        ).fetchall()
        threads = []
        for row in thread_rows:
            item = _thread_dict(row)
            message_rows = conn.execute(
                """
                SELECT id, conversation_id, role, message, created_at, meta_json
                FROM conversations
                WHERE username = ? AND conversation_id = ? ORDER BY id
                """,
                (user_id, row[0]),
            ).fetchall()
            item["messages"] = [_message_dict(message) for message in message_rows]
            threads.append(item)
        return threads
    finally:
        conn.close()
