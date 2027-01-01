"""Config, retrieval, prompt-file and answer-feedback behaviour."""

from pathlib import Path

import pytest

import backend.core.ai_engine as ai_engine
import backend.core.prompts as prompts
from backend.core import config
from backend.core.prompts import load_system_prompt
from backend.core.retrieval import (
    chunk_text,
    grounded_prompt,
    select_relevant_chunks,
    select_relevant_facts,
    trim_search_results,
)

PASSWORD = "a_valid_password_123"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _messages(client, headers, conversation_id):
    response = client.get(
        f"/chat/conversations/{conversation_id}/messages", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()["messages"]


# ── Configuration ────────────────────────────────────────────────────────────


def test_generation_and_retrieval_settings_are_loaded_and_sane():
    assert 0.0 <= config.OLLAMA_TEMPERATURE <= 1.0
    assert config.OLLAMA_MAX_TOKENS >= 1
    assert config.OLLAMA_NUM_CTX >= 1024
    assert config.OLLAMA_REPEAT_PENALTY >= 1.0
    assert 1 <= config.SEARCH_RESULT_COUNT <= 5
    assert config.SEARCH_PASSAGE_CHARS >= 100
    assert config.FILE_CHUNK_SIZE >= 200
    assert 0 <= config.FILE_CHUNK_OVERLAP < config.FILE_CHUNK_SIZE
    assert config.FILE_MAX_CHUNKS >= 1
    assert config.MEMORY_FACT_LIMIT >= 1
    assert config.LOG_TOTAL_MAX_MB >= 0
    assert isinstance(config.MODEL_PICKER_ENABLED, bool)
    assert isinstance(config.EXTRACT_THEN_ANSWER, bool)
    assert config.SYSTEM_PROMPT_PATH.endswith(".md")


# ── Retrieval helpers ────────────────────────────────────────────────────────


def test_chunk_text_is_bounded_and_preserves_content():
    text = " ".join(f"word{index}" for index in range(4000))
    chunks = chunk_text(text, chunk_size=300, overlap=50)
    assert len(chunks) > 1
    assert all(chunk.strip() for chunk in chunks)
    # A boundary may add one character after the split point.
    assert all(len(chunk) <= 301 for chunk in chunks)
    for word in ("word0", "word2500", "word3999"):
        assert any(word in chunk for chunk in chunks)


def test_chunk_text_handles_empty_and_crlf():
    assert chunk_text("") == []
    chunks = chunk_text("first\r\n\r\nsecond paragraph", chunk_size=200)
    assert chunks == ["first\n\nsecond paragraph"]


def test_select_relevant_chunks_prefers_the_answer_paragraph():
    filler = " ".join(f"filler{index}" for index in range(300))
    paragraphs = [filler for _ in range(6)]
    paragraphs[4] = "The workshop launch code for the demonstration is ZEBRA-2049."
    text = "\n\n".join(paragraphs)
    selected = select_relevant_chunks(text, "What is the launch code?", max_chunks=1)
    assert len(selected) == 1
    assert "ZEBRA-2049" in selected[0]


def test_trim_search_results_caps_count_and_passage_length():
    results = [
        {
            "title": "T" * 400,
            "url": f"https://example.com/{index}",
            "snippet": "  long   snippet " * 100,
        }
        for index in range(10)
    ]
    trimmed = trim_search_results(results, limit=2, passage_chars=100)
    assert len(trimmed) == 2
    assert all(len(item["snippet"]) <= 100 for item in trimmed)
    assert all(len(item["title"]) <= 200 for item in trimmed)
    assert trimmed[0]["url"] == "https://example.com/0"


def test_select_relevant_facts_keeps_only_a_few_matching_facts():
    facts = {
        "city": "Athens",
        "pet": "a cat",
        "hobby": "cycling",
        "drink": "coffee",
        "sport": "football",
        "color": "blue",
    }
    selected = select_relevant_facts(facts, "Which city do I live in?", limit=2)
    assert len(selected) == 2
    assert selected.get("city") == "Athens"
    assert select_relevant_facts({}, "anything") == {}


def test_grounded_prompt_puts_the_question_last():
    prompt = grounded_prompt("What is X?", ["first passage", "second passage"], "file")
    assert "first passage" in prompt
    assert "second passage" in prompt
    assert prompt.rstrip().endswith("Question: What is X?")
    assert "If they do not contain the answer, say so" in prompt


# ── Editable system prompt ───────────────────────────────────────────────────


def test_system_prompt_file_is_the_source_of_truth():
    expected = (PROJECT_ROOT / "backend" / "prompts" / "system.md").read_text(
        encoding="utf-8"
    ).strip()
    assert load_system_prompt() == expected
    assert "I'm not sure" in expected


def test_empty_system_prompt_fails_loudly(tmp_path, monkeypatch):
    empty = tmp_path / "empty.md"
    empty.write_text("   \n", encoding="utf-8")
    monkeypatch.setattr(prompts, "SYSTEM_PROMPT_PATH", str(empty))
    with pytest.raises(RuntimeError):
        prompts.load_system_prompt()


def test_ai_engine_builds_messages_from_the_prompt_loader(monkeypatch):
    monkeypatch.setattr(ai_engine, "load_system_prompt", lambda: "SENTINEL_PROMPT")
    messages = ai_engine.AIEngine()._build_messages("hello")
    assert messages[0] == {"role": "system", "content": "SENTINEL_PROMPT"}


# ── Generation options and model picker ─────────────────────────────────────


def test_generation_options_use_configured_values():
    options = ai_engine.AIEngine(model="some-local-model")._generation_options()
    assert options["temperature"] == config.OLLAMA_TEMPERATURE
    assert options["num_predict"] == config.OLLAMA_MAX_TOKENS
    assert options["num_ctx"] == config.OLLAMA_NUM_CTX
    assert "template" not in options


def test_model_picker_is_disabled_by_default_in_tests(client):
    headers = _auth(client, "feedback_models_user")
    response = client.get("/chat/models", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["enabled"] is False
    assert data["models"] == [config.OLLAMA_MODEL]
    assert response.headers["Cache-Control"] == "no-store"


def test_unlisted_model_is_rejected():
    from backend.core.models import model_is_allowed

    assert model_is_allowed(config.OLLAMA_MODEL) is True
    assert model_is_allowed("not-installed:99b") is False


# ── Answer feedback ─────────────────────────────────────────────────────────


def _chat_once(client, headers):
    response = client.post("/chat", json={"message": "calc 2+2"}, headers=headers)
    assert response.status_code == 200, response.text
    conversation_id = response.json()["conversation_id"]
    messages = _messages(client, headers, conversation_id)
    return conversation_id, messages


def test_feedback_requires_consent_and_valid_rating(client):
    headers = _auth(client, "feedback_consent")
    _conversation_id, messages = _chat_once(client, headers)
    assistant_id = messages[-1]["id"]

    response = client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": 1, "consent": False},
        headers=headers,
    )
    assert response.status_code == 400

    response = client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": 0, "consent": True},
        headers=headers,
    )
    assert response.status_code == 400


def test_feedback_is_owner_scoped_and_deletable(client):
    owner = _auth(client, "feedback_owner")
    stranger = _auth(client, "feedback_stranger")
    conversation_id, messages = _chat_once(client, owner)
    assistant_id = messages[-1]["id"]

    response = client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": -1, "note": "  too short  ", "consent": True},
        headers=owner,
    )
    assert response.status_code == 200, response.text
    saved = response.json()["feedback"]
    assert saved["rating"] == -1
    assert saved["note"] == "too short"
    assert saved["conversation_id"] == conversation_id

    listing = client.get(
        f"/chat/conversations/{conversation_id}/feedback", headers=owner
    )
    assert listing.status_code == 200, listing.text
    assert [item["message_id"] for item in listing.json()["feedback"]] == [assistant_id]

    # Feedback on someone else's message cannot be created or removed.
    assert client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": 1, "consent": True},
        headers=stranger,
    ).status_code == 404
    assert client.delete(
        f"/chat/messages/{assistant_id}/feedback", headers=stranger
    ).status_code == 404

    assert client.delete(
        f"/chat/messages/{assistant_id}/feedback", headers=owner
    ).status_code == 200
    assert client.delete(
        f"/chat/messages/{assistant_id}/feedback", headers=owner
    ).status_code == 404


def test_regenerating_an_answer_clears_its_feedback(client):
    headers = _auth(client, "feedback_regen")
    conversation_id, messages = _chat_once(client, headers)
    user_id = messages[0]["id"]
    assistant_id = messages[-1]["id"]

    client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": 1, "consent": True},
        headers=headers,
    )
    response = client.post(
        "/chat",
        json={
            "message": messages[0]["content"],
            "conversation_id": conversation_id,
            "regenerate_from_message_id": user_id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    listing = client.get(
        f"/chat/conversations/{conversation_id}/feedback", headers=headers
    )
    assert listing.json()["feedback"] == []


def test_deleting_a_thread_removes_its_feedback(client):
    headers = _auth(client, "feedback_thread_delete")
    conversation_id, messages = _chat_once(client, headers)
    assistant_id = messages[-1]["id"]
    client.put(
        f"/chat/messages/{assistant_id}/feedback",
        json={"rating": 1, "consent": True},
        headers=headers,
    )

    assert client.delete(
        f"/chat/conversations/{conversation_id}", headers=headers
    ).status_code == 200

    from backend.core.feedback import list_feedback

    assert list_feedback("feedback_thread_delete") == []


# ── Edit and rerun ──────────────────────────────────────────────────────────


def test_latest_user_message_can_be_edited_and_rerun(client):
    headers = _auth(client, "feedback_edit_rerun")
    conversation_id, messages = _chat_once(client, headers)
    user_id = messages[0]["id"]

    response = client.patch(
        f"/chat/conversations/{conversation_id}/messages/{user_id}",
        json={"message": "calc 3+3"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["message"]["content"] == "calc 3+3"

    response = client.post(
        "/chat",
        json={
            "message": "calc 3+3",
            "conversation_id": conversation_id,
            "regenerate_from_message_id": user_id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    after = _messages(client, headers, conversation_id)
    assert len(after) == 2
    assert after[0]["content"] == "calc 3+3"
    assert "6" in after[1]["content"]

    # An older user turn is no longer the latest and cannot be edited.
    client.post(
        "/chat",
        json={"message": "calc 9/3", "conversation_id": conversation_id},
        headers=headers,
    )
    stale = client.patch(
        f"/chat/conversations/{conversation_id}/messages/{user_id}",
        json={"message": "calc 4+4"},
        headers=headers,
    )
    assert stale.status_code == 409
