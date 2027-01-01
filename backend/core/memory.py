import contextvars
import json
from contextlib import contextmanager
from typing import Optional

from backend.core.db import get_connection
from backend.core.vector_memory import (
    delete_messages_sync,
    store_message_sync,
)
from backend.core.config import AI_MODE
from backend.core.conversations import ensure_default_conversation


# Regeneration must be read-only for structured memory. Brain and the model
# can both call remember() (direct extraction and tools), so a request-local
# guard covers every write path without teaching the model layer about SQL.
_memory_writes_allowed = contextvars.ContextVar(
    "cybertob_memory_writes_allowed", default=True
)


@contextmanager
def memory_write_policy(allowed: bool):
    token = _memory_writes_allowed.set(allowed)
    try:
        yield
    finally:
        _memory_writes_allowed.reset(token)


# Facts that describe one thing about a person. A new value replaces the
# old one ("I moved to Athens" must not leave "Nicosia" attached forever),
# so the memory viewer and the GDPR export show what is actually true.
SINGLE_VALUED_KEYS = frozenset(
    {"name", "location", "job", "language", "timezone"}
)


# 🧠 remember (a structured fact, e.g. name = "Alex")
def remember(user_id: str, key: str, value: str):
    """Store one fact. Returns True only when something changed.

    Single-valued keys keep exactly one row; everything else (`likes`,
    `favorite_*`, `learning`) accumulates distinct values without
    duplicates.
    """
    if not _memory_writes_allowed.get():
        return False

    key = (key or "").strip()[:60]
    value = (value or "").strip()[:200]
    if not key or not value:
        return False

    conn = get_connection()
    cursor = conn.cursor()
    try:
        if key in SINGLE_VALUED_KEYS:
            row = cursor.execute(
                """
                SELECT value FROM memory WHERE username = ? AND key = ?
                ORDER BY rowid DESC LIMIT 1
                """,
                (user_id, key),
            ).fetchone()
            if row and row[0] == value:
                return False
            # Replace rather than append, and clean up any rows an older
            # build left behind for the same key.
            cursor.execute(
                "DELETE FROM memory WHERE username = ? AND key = ?",
                (user_id, key),
            )
            cursor.execute(
                "INSERT INTO memory (username, key, value) VALUES (?, ?, ?)",
                (user_id, key, value),
            )
            conn.commit()
            return True

        # Brain and offline/native tool calling can notice the same
        # statement. Repeating an identical fact must not duplicate a row.
        row = cursor.execute(
            """
            SELECT 1 FROM memory
            WHERE username = ? AND key = ? AND value = ?
            LIMIT 1
            """,
            (user_id, key, value),
        ).fetchone()
        if row:
            return False

        cursor.execute(
            "INSERT INTO memory (username, key, value) VALUES (?, ?, ?)",
            (user_id, key, value),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def clear_memory(user_id: str) -> int:
    """Forget every structured fact for one account. Returns rows removed."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM memory WHERE username = ?", (user_id,)
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


# 🧠 recall latest value
def recall(user_id: str, key: str):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT value FROM memory
        WHERE username = ? AND key = ?
        ORDER BY rowid DESC
        LIMIT 1
        """,
        (user_id, key),
    )

    row = cursor.fetchone()
    conn.close()

    return row[0] if row else None


# 🧠 get all memory
def get_all_memory(user_id: str):
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT key, value FROM memory WHERE username = ?",
        (user_id,),
    )

    rows = cursor.fetchall()
    conn.close()

    return {k: v for k, v in rows}


def list_memory_items(user_id: str, limit: int = 1000):
    """Lossless rows for the memory viewer/export, including duplicate keys."""
    safe_limit = max(1, min(int(limit), 5000))
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT rowid, key, value FROM memory
            WHERE username = ? ORDER BY rowid DESC LIMIT ?
            """,
            (user_id, safe_limit),
        ).fetchall()
    finally:
        conn.close()
    return [{"id": row[0], "key": row[1], "value": row[2]} for row in rows]


def delete_memory_item(user_id: str, memory_id: int) -> bool:
    conn = get_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM memory WHERE rowid = ? AND username = ?",
            (memory_id, user_id),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


# ── Conversation history ────────────────────────────────────────────────
# This is separate from the "facts" memory above. Facts are structured
# (name=Alex). Conversation history is the raw back-and-forth, which a
# real LLM needs so it can hold a coherent multi-turn conversation instead
# of treating every message as if it just woke up.


def save_message(
    user_id: str,
    role: str,
    message: str,
    conversation_id: Optional[int] = None,
    meta: Optional[dict] = None,
):
    """Save one message and return its SQL ID for history/vector references.

    `meta` is provenance for an assistant answer (sources, verification,
    follow-ups). It is stored with the row so reopening a thread can show
    the same receipts; user messages never carry it.
    """
    if conversation_id is None:
        conversation_id = ensure_default_conversation(user_id)["id"]

    meta_json = json.dumps(meta, ensure_ascii=False) if meta else None

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO conversations (username, role, message, conversation_id, meta_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, role, message, conversation_id, meta_json),
    )

    conn.commit()
    message_id = cursor.lastrowid
    conn.close()

    # Also store in vector memory for semantic search (only in ollama mode).
    if AI_MODE == "ollama":
        store_message_sync(
            user_id,
            role,
            message,
            message_id,
            conversation_id=conversation_id,
        )
    return message_id


def replace_assistant_message(
    user_id: str,
    conversation_id: int,
    assistant_message_id: int,
    message: str,
    meta: Optional[dict] = None,
):
    """Replace the latest answer in place; never append a second answer."""
    meta_json = json.dumps(meta, ensure_ascii=False) if meta else None
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE conversations SET message = ?, meta_json = ?
            WHERE id = ? AND username = ? AND conversation_id = ?
              AND role = 'assistant'
            """,
            (message, meta_json, assistant_message_id, user_id, conversation_id),
        )
        # Feedback belongs to the answer that was actually rated. Once that
        # answer is replaced, the old rating must not describe the new text.
        conn.execute(
            "DELETE FROM message_feedback WHERE message_id = ? AND username = ?",
            (assistant_message_id, user_id),
        )
        conn.commit()
        if cursor.rowcount != 1:
            raise ValueError("The answer being regenerated no longer exists.")
    finally:
        conn.close()

    if AI_MODE == "ollama":
        # The previous answer must not remain retrievable or appear in a
        # later GDPR vector export under the same SQL message ID.
        delete_messages_sync(user_id, [assistant_message_id])
        store_message_sync(
            user_id,
            "assistant",
            message,
            assistant_message_id,
            conversation_id=conversation_id,
        )
    return assistant_message_id


def update_user_message(
    user_id: str,
    conversation_id: int,
    message_id: int,
    message: str,
) -> bool:
    """Edit the latest user turn in place, including its vector copy."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE conversations SET message = ?
            WHERE id = ? AND username = ? AND conversation_id = ? AND role = 'user'
            """,
            (message, message_id, user_id, conversation_id),
        )
        conn.commit()
        if cursor.rowcount != 1:
            return False
    finally:
        conn.close()

    if AI_MODE == "ollama":
        delete_messages_sync(user_id, [message_id])
        store_message_sync(
            user_id,
            "user",
            message,
            message_id,
            conversation_id=conversation_id,
        )
    return True


def get_recent_history(
    user_id: str,
    limit: int = 10,
    conversation_id: Optional[int] = None,
    before_id: Optional[int] = None,
):
    """Return recent messages oldest first, optionally scoped to one thread.

    before_id excludes the just-saved current user message (and, during
    regeneration, the old answer) from model context. The two-argument call
    remains account-wide for old clients and the flat GDPR export.
    """
    sql = "SELECT role, message FROM conversations WHERE username = ?"
    params = [user_id]
    if conversation_id is not None:
        sql += " AND conversation_id = ?"
        params.append(conversation_id)
    if before_id is not None:
        sql += " AND id < ?"
        params.append(before_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(sql, params)
    rows = cursor.fetchall()
    conn.close()

    rows.reverse()
    return [{"role": role, "content": message} for role, message in rows]
