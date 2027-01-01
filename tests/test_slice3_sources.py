"""Slice 3: structured sources, verification and suggested follow-ups."""

import io
import json

from backend.core.sources import (
    build_answer_meta,
    build_source_summary,
    extract_urls,
    extract_verification,
    host_label,
    record_tool_source,
    suggest_followups,
)


PASSWORD = "a_valid_password_123"


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post("/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_url_extraction_is_unique_and_http_only():
    text = (
        "see https://example.com/a, then https://example.com/a again, "
        "and https://other.org/path). javascript:alert(1) is not a link."
    )
    assert extract_urls(text) == [
        "https://example.com/a",
        "https://other.org/path",
    ]


def test_verification_note_is_parsed():
    text = (
        "\n\n---\n✅ **Verified**: This answer is based on information "
        "confirmed across multiple independent sources (confidence: 85%)."
    )
    assert extract_verification(text) == {"status": "verified", "confidence": 85}


def test_sources_merge_instead_of_duplicating():
    context = {}
    record_tool_source(
        context,
        "search_web",
        {"query": "cybertob"},
        '[search] Based on web search results (source: https://a.example/x)',
    )
    record_tool_source(
        context,
        "search_web",
        {"query": "cybertob"},
        '[search] Based on web search results (source: https://b.example/y)',
    )
    record_tool_source(
        context,
        "read_file",
        {"filename": "notes.txt"},
        "Contents of notes.txt",
    )
    summary = build_source_summary(context)
    assert summary["primary"] == "search"
    assert len(summary["sources"]) == 2
    assert summary["sources"][0]["urls"] == [
        "https://a.example/x",
        "https://b.example/y",
    ]
    assert summary["sources"][1]["type"] == "file"


def test_knowledge_base_hit_is_labelled_and_prioritised():
    context = {}
    record_tool_source(
        context,
        "search_web",
        {"query": "old question"},
        "[knowledge_base] stored answer (Sources: https://example.com)",
    )
    summary = build_source_summary(context)
    assert summary["primary"] == "knowledge_base"
    assert summary["sources"][0]["label"] == "Knowledge base"
    assert summary["sources"][0]["cached"] is True


def test_failed_tool_result_is_not_a_source():
    context = {}
    record_tool_source(
        context, "search_web", {"query": "q"}, "[error] Tool search_web failed"
    )
    assert build_source_summary(context)["primary"] == "chat"
    assert context.get("_sources", []) == []


def test_follow_ups_are_removed():
    sources = [{"type": "file", "filename": "notes.txt"}]
    assert suggest_followups("What is in notes.txt?", sources) == []
    plain = suggest_followups("Explain recursion", [])
    assert plain == []


def test_answer_meta_shape_is_stable():
    context = {}
    record_tool_source(
        context,
        "get_weather",
        {"query": "Athens"},
        "🌤️ Weather in Athens, Greece:\n  Temperature: 21.0°C",
    )
    meta = build_answer_meta(context, "weather in Athens", "It is sunny")
    assert meta["source"] == "weather"
    assert meta["sources"][0]["query"] == "Athens"
    assert meta["verification"] is None
    assert meta["follow_ups"] == []
    # Must survive the JSON round trip used for conversations.meta_json.
    assert json.loads(json.dumps(meta)) == meta


def test_host_label_strips_www_and_never_exposes_credentials():
    assert host_label("https://user:pass@www.example.com/path") == "example.com"
    assert host_label("not a url") == "source"


def test_chat_response_and_history_carry_file_sources(client):
    headers = _auth(client, "slice3_file_user")
    upload = client.post(
        "/upload",
        headers=headers,
        files={
            "file": (
                "receipts.txt",
                io.BytesIO(b"The launch code in this file is ORANGE77."),
                "text/plain",
            )
        },
    )
    assert upload.status_code == 200, upload.text

    response = client.post(
        "/chat",
        json={"message": "what does receipts.txt say the code is"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["source"] == "file"
    assert data["sources"][0]["type"] == "file"
    assert data["sources"][0]["filename"] == "receipts.txt"
    assert data["follow_ups"] == []

    thread = client.get("/chat/conversations", headers=headers).json()["conversations"][0]
    messages = client.get(
        f"/chat/conversations/{thread['id']}/messages", headers=headers
    ).json()["messages"]
    assistant = messages[-1]
    assert assistant["role"] == "assistant"
    assert assistant["sources"][0]["filename"] == "receipts.txt"
    assert assistant["follow_ups"] == data["follow_ups"]


def test_stream_done_event_contains_receipts(client):
    headers = _auth(client, "slice3_stream_user")
    response = client.post(
        "/chat/stream",
        json={"message": "Explain what a hash table is"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    done = None
    for line in response.text.splitlines():
        if not line.startswith("data: "):
            continue
        payload = json.loads(line[6:])
        if payload.get("type") == "done":
            done = payload
    assert done is not None
    assert "sources" in done
    assert "follow_ups" in done
    assert done["assistant_message_id"]
    assert isinstance(done["follow_ups"], list)
