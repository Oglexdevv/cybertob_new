"""Grounding for questions that name an uploaded file.

The local 7B model does not reliably call read_file even when the question
contains the filename, and then invents plausible details. `_build_messages`
now supplies the matching passages as context, so the answer is grounded
whether or not the model also calls the tool.
"""

from backend.core import ai_engine, sources
from backend.core.db import get_connection

TEXT = """Workshop arrangements

The spring workshop takes place in Thessaloniki. Registration opens at 09:30.
The launch code for the demonstration is ZEBRA-2049.
Bring a printed ticket and a laptop. Lunch is not included.
"""


def _make_upload(username: str, filename: str, status: str = "ok"):
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO users (username, password, role) "
            "VALUES (?, '', 'user')",
            (username,),
        )
        cursor = conn.execute(
            "INSERT INTO uploads (username, original_filename, stored_filename, "
            "size_bytes) VALUES (?, ?, ?, ?)",
            (username, filename, filename, len(TEXT)),
        )
        conn.execute(
            "INSERT INTO file_contents (upload_id, extracted_text, extraction_status) "
            "VALUES (?, ?, ?)",
            (cursor.lastrowid, TEXT, status),
        )
        conn.commit()
    finally:
        conn.close()


def _system_text(messages) -> str:
    return " ".join(
        message["content"] for message in messages if message["role"] == "system"
    )


def test_named_file_is_grounded_without_a_tool_call():
    username = "grounding_user"
    _make_upload(username, "notes_grounding.txt")

    context = {"user_id": username, "history": [], "uploaded_files": ["notes_grounding.txt"]}
    messages = ai_engine.AIEngine()._build_messages(
        "What is the launch code in notes_grounding.txt?", context
    )

    combined = _system_text(messages)
    assert "ZEBRA-2049" in combined
    assert 'Passages from the uploaded file "notes_grounding.txt"' in combined

    summary = sources.build_source_summary(context)
    assert summary["primary"] == "file"
    assert summary["sources"][0]["filename"] == "notes_grounding.txt"


def test_unrelated_question_does_not_inject_file_text():
    username = "grounding_quiet_user"
    _make_upload(username, "notes_quiet.txt")

    context = {"user_id": username, "history": [], "uploaded_files": ["notes_quiet.txt"]}
    messages = ai_engine.AIEngine()._build_messages("What is 2 times 21?", context)

    combined = _system_text(messages)
    assert "ZEBRA-2049" not in combined
    assert sources.build_source_summary(context)["primary"] == "chat"


def test_unreadable_file_is_not_grounded():
    username = "grounding_broken_user"
    _make_upload(username, "notes_broken.txt", status="empty")

    context = {"user_id": username, "history": [], "uploaded_files": ["notes_broken.txt"]}
    messages = ai_engine.AIEngine()._build_messages(
        "What is the launch code in notes_broken.txt?", context
    )

    assert "ZEBRA-2049" not in _system_text(messages)
    assert sources.build_source_summary(context)["primary"] == "chat"
