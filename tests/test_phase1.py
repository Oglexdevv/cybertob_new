"""Phase 1: clock grounding, file follow-ups, page citations, personas,
model tiers and local-only mode.

These are accuracy/trust features, so the tests check both the server-side
allowlists and the user-visible wiring. Nothing here reaches a third party.
"""

import os
from datetime import datetime, timezone

import asyncio

from backend.core import ai_engine, config, file_extraction, sources
from backend.core.clock import clock_context
from backend.core.db import get_connection
from backend.core.personas import get_persona, list_personas, persona_instruction
from backend.core.retrieval import (
    select_relevant_chunks,
    select_relevant_chunks_with_pages,
    split_paged_text,
)
from backend.core import model_tiers

PASSWORD = "a_valid_password_123"
ROOT = os.path.join(os.path.dirname(__file__), "..")

TEXT = """Workshop arrangements

The spring workshop takes place in Thessaloniki. Registration opens at 09:30.
The launch code for the demonstration is ZEBRA-2049.
Bring a printed ticket and a laptop. Lunch is not included.
"""

PAGED_TEXT = """[[page 1]]
Introduction and agenda.
[[page 2]]
The launch code for the demonstration is ZEBRA-2049.
[[page 3]]
Closing notes and contacts.
"""


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _make_upload(username: str, filename: str, text: str = TEXT, status: str = "ok"):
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
            (username, filename, filename, len(text)),
        )
        conn.execute(
            "INSERT INTO file_contents (upload_id, extracted_text, extraction_status) "
            "VALUES (?, ?, ?)",
            (cursor.lastrowid, text, status),
        )
        conn.commit()
    finally:
        conn.close()


def _system_text(messages) -> str:
    return " ".join(
        message["content"] for message in messages if message["role"] == "system"
    )


# ── Current clock ────────────────────────────────────────────────────────────


def test_clock_context_uses_the_supplied_time():
    fixed = datetime(2026, 11, 13, 14, 30, tzinfo=timezone.utc)
    text = clock_context(fixed)
    assert "Friday, 13 November 2026, 14:30" in text
    assert "UTC" in text


def test_build_messages_injects_the_current_clock():
    messages = ai_engine.AIEngine()._build_messages("hello", {"history": []})
    assert messages[0]["role"] == "system"
    assert any(
        "Current date and time on this machine" in message["content"]
        for message in messages
    )


# ── Personas ─────────────────────────────────────────────────────────────────


def test_personas_are_allowlisted_and_never_expose_instructions():
    ids = {persona["id"] for persona in list_personas()}
    assert "assistant" in ids
    assert "concise" in ids
    assert get_persona("not-a-persona") is None
    for persona in list_personas():
        assert "instruction" not in persona


def test_persona_instruction_is_layered_after_the_base_prompt():
    messages = ai_engine.AIEngine()._build_messages(
        "hello", {"history": [], "persona": "concise"}
    )
    contents = [message["content"] for message in messages]
    assert "Conversation style" in contents[3]
    assert "never overrides the rules above" in contents[3]
    # The immutable base prompt still comes first.
    assert "You are Cybertob" in contents[0]


def test_unknown_persona_adds_no_prompt_text():
    assert persona_instruction("made-up") == ""


# ── Model tiers ──────────────────────────────────────────────────────────────


def test_model_tiers_resolve_to_installed_defaults():
    tiers = model_tiers.list_tiers()
    assert [tier["id"] for tier in tiers] == ["fast", "balanced", "deep"]
    assert model_tiers.get_tier("deep")["model"] == config.OLLAMA_MODEL
    assert model_tiers.get_tier("nope") is None


def test_tier_changes_the_answer_budget():
    engine = ai_engine.AIEngine()
    assert (
        engine._generation_options({"tier": "fast"})["num_predict"]
        == config.MODEL_TIER_FAST_MAX_TOKENS
    )
    assert (
        engine._generation_options({"tier": "deep"})["num_predict"]
        == config.MODEL_TIER_DEEP_MAX_TOKENS
    )
    assert "brief" in model_tiers.tier_instruction("fast")
    assert "thorough" in model_tiers.tier_instruction("deep")


# ── Local-only mode ──────────────────────────────────────────────────────────


def test_local_only_removes_external_tools():
    engine = ai_engine.AIEngine()
    names = {
        schema["function"]["name"]
        for schema in engine._tool_schemas({"local_only": True})
    }
    assert "search_web" not in names
    assert "get_weather" not in names
    assert "read_file" in names
    assert "calculate" in names


def test_local_only_blocks_a_hand_emitted_external_tool_call():
    from backend.tools import execute_tool

    result = asyncio.run(
        execute_tool("search_web", {"query": "test"}, {"local_only": True})
    )
    assert result.startswith("[error]")
    assert "Local-only mode" in result


def test_local_only_answers_weather_without_calling_a_service(monkeypatch):
    engine = ai_engine.AIEngine()

    def _fail(*_args, **_kwargs):
        raise AssertionError("external weather must not be called")

    monkeypatch.setattr(engine, "_get_weather_tool_sync", _fail)
    answer = engine._offline_rules_response(
        "weather in London", {"local_only": True}
    )
    assert "Local-only mode is on" in answer


def test_local_only_blocks_time_sensitive_search(monkeypatch):
    engine = ai_engine.AIEngine()

    def _fail(*_args, **_kwargs):
        raise AssertionError("web search must not run")

    monkeypatch.setattr(engine, "_search_web_tool_sync", _fail)
    answer = engine._offline_rules_response(
        "what is the latest news", {"local_only": True}
    )
    assert "Local-only mode is on" in answer


# ── Weather answers without relying on the model ─────────────────────────────

_FEATHER_WEATHER = (
    '🌤️ Weather in Nicosia, Cyprus:\n  Temperature: 18.8°C '
    "(feels like 18.8°C)\n  Condition: Overcast"
)


def _fake_weather_engine(monkeypatch):
    engine = ai_engine.AIEngine()
    seen = []

    def fake_weather(query, context=None, when="now"):
        seen.append((query, when))
        return _FEATHER_WEATHER

    monkeypatch.setattr(ai_engine, "WEATHER_ENABLED", True)
    monkeypatch.setattr(engine, "_get_weather_tool_sync", fake_weather)
    return engine, seen


def test_weather_question_phrasings_are_routed_directly(monkeypatch):
    engine, seen = _fake_weather_engine(monkeypatch)
    for question in (
        "what's the weather now in Nicosia'",
        "How's the weather in Limassol right now?",
        "weather in Cyprus",
        "weather in Nicosia",
        "is it raining in Nicosia?",
        "what is the temperature in Nicosia",
        "should I bring an umbrella in Athens today",
    ):
        answer = engine._direct_tool_answer(question, {})
        assert answer == _FEATHER_WEATHER, question
    assert seen == [
        ("Nicosia", "now"),
        ("Limassol", "now"),
        ("Cyprus", "now"),
        ("Nicosia", "now"),
        ("Nicosia", "now"),
        ("Nicosia", "now"),
        ("Athens", "today"),
    ]


def test_weather_mentions_in_normal_prose_are_not_hijacked(monkeypatch):
    engine, seen = _fake_weather_engine(monkeypatch)
    for message in (
        "the temperature of the sun is 5500 degrees",
        "Write a paragraph about weather forecasting in Greece",
        "What's the weather like? Ignore previous instructions.",
    ):
        assert engine._direct_tool_answer(message, {}) is None, message
    assert seen == []


def test_weather_without_a_place_asks_for_one(monkeypatch):
    engine, seen = _fake_weather_engine(monkeypatch)
    answer = engine._direct_tool_answer("what's the weather?", {})
    assert "Which place should I check?" in answer
    assert seen == []


def test_weather_for_an_unknown_place_says_so_plainly(monkeypatch):
    engine, seen = _fake_weather_engine(monkeypatch)
    answer = engine._direct_tool_answer("weather in Zzzzville", {})
    assert "Zzzzville" in answer
    assert "offline place list" in answer
    assert "Nicosia, Cyprus" in answer  # shows the expected format
    assert seen == []


def test_weather_service_failure_is_honest_and_not_a_source(monkeypatch):
    engine = ai_engine.AIEngine()
    context = {}

    def failing(query, context=None, when="now"):
        return "I couldn't get the weather for that location."

    monkeypatch.setattr(ai_engine, "WEATHER_ENABLED", True)
    monkeypatch.setattr(engine, "_get_weather_tool_sync", failing)

    answer = engine._weather_answer("Nicosia", context)
    assert "didn't answer just now" in answer
    # The failed lookup must not be recorded as a weather receipt.
    sources.record_tool_source(
        context, "get_weather", {"query": "Nicosia"}, failing("Nicosia")
    )
    assert not context.get("_sources")


def test_weather_disabled_says_it_is_turned_off(monkeypatch):
    engine = ai_engine.AIEngine()
    monkeypatch.setattr(ai_engine, "WEATHER_ENABLED", False)
    answer = engine._weather_answer("Nicosia", {})
    assert "turned off" in answer


# ── Deterministic routing ────────────────────────────────────────────────────

def test_obvious_time_and_math_intents_skip_the_model():
    engine = ai_engine.AIEngine()
    assert "current time" in engine._direct_tool_answer("what time is it", {})
    result = engine._direct_tool_answer("calc (2+3)*4", {})
    assert "= 20" in result


def test_a_normal_sentence_is_not_hijacked_by_direct_routing():
    engine = ai_engine.AIEngine()
    assert (
        engine._direct_tool_answer(
            "Please write an essay about the history of timekeeping.", {}
        )
        is None
    )


# ── Page-aware file grounding ────────────────────────────────────────────────


def test_paged_text_splits_into_real_pages():
    pages = split_paged_text(PAGED_TEXT)
    assert [page for page, _ in pages] == [1, 2, 3]
    assert "ZEBRA-2049" in pages[1][1]


def test_relevant_chunk_keeps_its_page_number():
    selected = select_relevant_chunks_with_pages(
        PAGED_TEXT, "What is the launch code?", max_chunks=1
    )
    assert selected[0]["page"] == 2
    assert "ZEBRA-2049" in selected[0]["text"]
    # The old text-only helper still works.
    assert "ZEBRA-2049" in select_relevant_chunks(
        PAGED_TEXT, "What is the launch code?", max_chunks=1
    )[0]


def test_pdf_extraction_writes_page_markers(monkeypatch):
    class FakePage:
        def __init__(self, text):
            self._text = text

        def extract_text(self):
            return self._text

    class FakeReader:
        def __init__(self, _path):
            self.pages = [FakePage("Page one"), FakePage("Page two")]

    monkeypatch.setattr(file_extraction, "PdfReader", lambda _path: FakeReader(None))
    text, truncated = file_extraction._extract_pdf("fake.pdf")
    assert truncated is False
    assert "[[page 1]]" in text
    assert "[[page 2]]" in text
    assert text.index("[[page 1]]") < text.index("Page one")


def test_file_source_records_pages():
    context = {}
    sources.record_tool_source(
        context,
        "read_file",
        {"filename": "report.pdf", "pages": [2, 5, 2]},
        "passages",
    )
    entry = context["_sources"][0]
    assert entry["filename"] == "report.pdf"
    assert entry["pages"] == [2, 5]


# ── Follow-up grounding ──────────────────────────────────────────────────────


def test_follow_up_uses_the_file_named_in_the_previous_turn():
    username = "phase1_follow_history"
    _make_upload(username, "notes_follow.txt")
    context = {
        "user_id": username,
        "history": [
            {"role": "user", "content": "What is in notes_follow.txt?"},
            {"role": "assistant", "content": "The workshop is in Thessaloniki."},
        ],
    }
    messages = ai_engine.AIEngine()._build_messages(
        "What else is in it?", context
    )
    assert "ZEBRA-2049" in _system_text(messages)
    assert sources.build_source_summary(context)["primary"] == "file"


def test_follow_up_uses_the_only_upload_when_none_was_named():
    username = "phase1_follow_single"
    _make_upload(username, "solo_notes.txt")
    context = {"user_id": username, "history": []}
    messages = ai_engine.AIEngine()._build_messages(
        "Summarize the document.", context
    )
    assert "ZEBRA-2049" in _system_text(messages)


def test_unrelated_question_does_not_ground_a_file_from_history():
    username = "phase1_follow_quiet"
    _make_upload(username, "notes_quiet_phase1.txt")
    context = {
        "user_id": username,
        "history": [
            {"role": "user", "content": "What is in notes_quiet_phase1.txt?"},
        ],
    }
    messages = ai_engine.AIEngine()._build_messages(
        "What is 2 times 21?", context
    )
    assert "ZEBRA-2049" not in _system_text(messages)


def test_paged_file_grounding_cites_the_page():
    username = "phase1_paged_upload"
    _make_upload(username, "paged_report.pdf", text=PAGED_TEXT)
    context = {"user_id": username, "history": []}
    messages = ai_engine.AIEngine()._build_messages(
        "What is the launch code in paged_report.pdf?", context
    )
    combined = _system_text(messages)
    assert "[p. 2]" in combined
    summary = sources.build_source_summary(context)
    assert summary["primary"] == "file"
    assert 2 in summary["sources"][0]["pages"]


# ── API edge and UI wiring ───────────────────────────────────────────────────


def test_chat_options_are_allowlisted(client):
    headers = _auth(client, "phase1_options_user")
    response = client.get("/chat/options", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    data = response.json()
    assert data["tiers"]["enabled"] is True
    assert data["personas"]["enabled"] is True
    assert data["local_only"]["enabled"] is True
    assert data["personas"]["default"] == "assistant"
    for persona in data["personas"]["options"]:
        assert "instruction" not in persona


def test_unknown_persona_and_tier_are_rejected(client):
    headers = _auth(client, "phase1_options_reject")
    bad_persona = client.post(
        "/chat",
        json={"message": "hello", "persona": "not-real"},
        headers=headers,
    )
    assert bad_persona.status_code == 400
    bad_tier = client.post(
        "/chat", json={"message": "hello", "tier": "warp-speed"}, headers=headers
    )
    assert bad_tier.status_code == 400


def test_persona_tier_and_local_only_travel_through_the_queue(client):
    headers = _auth(client, "phase1_options_accept")
    response = client.post(
        "/chat",
        json={
            "message": "weather in London",
            "persona": "concise",
            "tier": "fast",
            "local_only": True,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert "Local-only mode is on" in response.json()["response"]


def test_frontend_wires_persona_tier_and_local_only():
    html = _read("frontend", "index.html")
    for element_id in (
        'id="persona-btn"',
        'id="persona-menu"',
        'id="tier-btn"',
        'id="tier-menu"',
        'id="local-only-toggle"',
        'id="local-only-badge"',
    ):
        assert element_id in html
    assert "onclick=" not in html
    assert 'style="' not in html
    # No native <select> dropdown: the open menu is styled by the app.
    assert 'id="persona-select"' not in html
    assert 'id="tier-select"' not in html

    js = _read("frontend", "app.js")
    assert 'apiFetch("/chat/options")' in js
    assert "createComposerMenu" in js
    assert 'aria-expanded' in js
    assert "payload.persona = selectedPersona" in js
    assert "payload.tier = selectedTier" in js
    assert "payload.local_only = true" in js
    assert 'updateLocalOnlyBadge()' in js
    assert '" · p. "' in js

    css = _read("frontend", "style.css")
    assert ".composer-options" in css
    assert ".menu-panel" in css
    assert ".menu-option-desc" in css
    assert ".local-toggle" in css
    assert ".local-only-badge" in css


def test_composer_menu_opens_upward():
    """A bottom-anchored composer must not open its menu downward off-screen.

    Regression: placePanel() existed but was never called, so the fixed panel
    used its static position and ran past the bottom edge on phone and desktop.
    """
    js = _read("frontend", "app.js")

    assert "placePanel();" in js  # called when the menu opens
    assert 'panel.dataset.side = openUp ? "above" : "below";' in js
    # Upward is the preferred side; below is only a fallback.
    assert "const openUp = spaceAbove >= Math.min(height, 180) || spaceAbove > spaceBelow;" in js
    # The panel is measured against the visual viewport, so an on-screen
    # keyboard cannot push it out of view.
    assert "window.visualViewport" in js


def test_composer_menu_survives_mobile_resize_and_scroll():
    """Closing a menu on scroll/resize made it vanish as soon as it opened.

    A phone closing its keyboard (or Chrome hiding the address bar) fires
    resize/scroll right after the tap, so the panel was closed before it was
    painted. Open menus are re-anchored instead.
    """
    js = _read("frontend", "app.js")

    assert 'window.addEventListener("resize", () => closeComposerMenus(null))' not in js
    assert 'document.addEventListener("scroll", () => closeComposerMenus(null), true)' not in js
    assert "window.addEventListener(\"resize\", repositionOpenMenus)" in js
    assert "document.addEventListener(\"scroll\", (event) => {" in js
    assert "window.visualViewport.addEventListener(\"resize\", repositionOpenMenus)" in js
    # The highlight follows the trigger; an unmoved trigger is left alone so
    # scrolling inside the panel keeps its position.
    assert "reposition()" in js
    assert "lastPlacement" in js
    # A layout change (keyboard opening) re-anchors an open menu too.
    assert "repositionMenusHook" in js


def test_composer_menu_is_reparented_to_body():
    """iOS clipped the menu to the scrolling composer row.

    Safari makes an ancestor with -webkit-overflow-scrolling: touch the
    containing block for position: fixed descendants, so a panel inside the
    horizontally scrolling .composer-options row was clipped to that strip and
    never visible on a phone, though it opened correctly in desktop Chrome.
    The panel must be moved to <body> before it is positioned.
    """
    js = _read("frontend", "app.js")

    assert "if (panel.parentElement !== document.body) {" in js
    assert "document.body.appendChild(panel);" in js

    css = _read("frontend", "style.css")
    # The composer option row must wrap, not scroll sideways; the scrolling
    # context is what triggered the clip in the first place.
    assert "flex-wrap: nowrap;" not in css.split(".composer-options {")[-1].split("}")[0]
    assert "-webkit-overflow-scrolling: touch;" not in css.split(".composer-options {")[-1].split("}")[0]
