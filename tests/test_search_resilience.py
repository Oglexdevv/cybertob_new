# Search failures should never end as "I stopped" with nothing to show.
#
# These tests pin the three layers of the fix:
# 1. A timeout long enough for a cold local model (and keep_alive so a
#    cold load is rare; background warm-up so the first question is not
#    the one that pays it).
# 2. Deterministic search for unmistakable current-events questions, so
#    the model does not have to remember to call the tool.
# 3. A readable answer built from the search passages when the model
#    still fails after a successful search.

import json

import httpx
import pytest

import backend.core.ai_engine as ai_engine
import backend.core.config as config
import backend.main as main
from backend.core.search_intent import detect_current_events_query


# ── Timeouts and model residency ────────────────────────────────────────


def test_config_leaves_room_for_a_cold_model_start():
    assert config.TOOL_TIMEOUT_SECONDS >= 120
    assert config.OLLAMA_KEEP_ALIVE


def test_ollama_payloads_keep_the_model_loaded(monkeypatch):
    captured = {}

    class FakeStream:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_lines(self):
            return iter(self._lines)

    def fake_stream(*args, **kwargs):
        captured["payload"] = kwargs["json"]
        return FakeStream(
            [json.dumps({"message": {"content": "hi"}, "done": True})]
        )

    monkeypatch.setattr(ai_engine.httpx, "stream", fake_stream)

    text = "".join(
        ai_engine.AIEngine()._call_ollama_simple_stream(
            [{"role": "user", "content": "hello"}]
        )
    )

    assert text == "hi"
    assert captured["payload"]["keep_alive"] == config.OLLAMA_KEEP_ALIVE


def test_warmup_is_skipped_outside_ollama_mode(monkeypatch):
    started = []

    class ThreadStub:
        def __init__(self, *args, **kwargs):
            started.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(main.threading, "Thread", ThreadStub)
    monkeypatch.setattr(main, "AI_MODE", "offline_rules")
    monkeypatch.setattr(main, "OLLAMA_WARMUP_ENABLED", True)

    main._start_model_warmup()

    assert started == []


def test_warmup_starts_in_ollama_mode(monkeypatch):
    started = []

    class ThreadStub:
        def __init__(self, *args, **kwargs):
            started.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(main.threading, "Thread", ThreadStub)
    monkeypatch.setattr(main, "AI_MODE", "ollama")
    monkeypatch.setattr(main, "OLLAMA_WARMUP_ENABLED", True)

    main._start_model_warmup()

    assert started == ["ollama-warmup"]


# ── Current-events intent ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "message,expected",
    [
        (
            "what happened in America in 2026",
            ("America in 2026", False),
        ),
        (
            "tell me about the america in 2026",
            ("america in 2026", False),
        ),
        (
            "What's happening in Cyprus?",
            ("Cyprus news", True),
        ),
        (
            "latest news about the stock market",
            ("stock market news", True),
        ),
        (
            "what happened in America",
            ("America", False),
        ),
    ],
)
def test_obvious_news_questions_are_recognised(message, expected):
    assert detect_current_events_query(message) == expected


@pytest.mark.parametrize(
    "message",
    [
        "what happened in my life",
        "what happened in 1066",
        "what happened in the uploaded file",
        "what happened in the meeting",
        "what happened in chapter 3",
        "tell me about world war 2",
        "what happened in this conversation",
        "what happened in the story",
        "explain photosynthesis",
        "write a poem about 2026",
    ],
)
def test_private_or_historical_questions_fall_through(message):
    assert detect_current_events_query(message) is None


# ── Grounding runs before the model ─────────────────────────────────────


def test_grounding_runs_the_search_and_blocks_a_duplicate(monkeypatch):
    engine = ai_engine.AIEngine()
    engine.mode = "ollama"
    calls = []

    def fake_search(query, time_sensitive=False, context=None):
        calls.append((query, time_sensitive))
        return (
            "[search] Relevant web search passages:\n"
            "1. America in 2026: An event happened "
            "(source: https://example.com/a)\n"
            "Question: America in 2026"
        )

    monkeypatch.setattr(engine, "_search_web_tool_sync", fake_search)
    context = {}

    grounding = engine._search_grounding("what happened in America in 2026", context)

    assert calls == [("America in 2026", False)]
    assert "Fresh web search results" in grounding
    assert "https://example.com/a" in grounding
    assert context["_search_grounded"] is True
    assert "search_web" in context["_tools_used"]

    names = [
        schema["function"]["name"]
        for schema in engine._tool_schemas(context)
    ]
    assert "search_web" not in names


def test_grounding_respects_local_only(monkeypatch):
    engine = ai_engine.AIEngine()
    engine.mode = "ollama"

    def fail_search(*args, **kwargs):
        raise AssertionError("local-only mode must not search")

    monkeypatch.setattr(engine, "_search_web_tool_sync", fail_search)

    assert (
        engine._search_grounding(
            "what happened in America in 2026", {"local_only": True}
        )
        == ""
    )


def test_build_messages_adds_the_search_passages(monkeypatch):
    engine = ai_engine.AIEngine()
    engine.mode = "ollama"

    monkeypatch.setattr(
        engine,
        "_search_web_tool_sync",
        lambda query, time_sensitive=False, context=None: (
            "[search] Relevant web search passages:\n"
            "1. Example: A fact (source: https://example.com/x)\n"
            "Question: Example"
        ),
    )

    messages = engine._build_messages(
        "what happened in America in 2026", {"history": []}
    )

    system_text = "\n".join(
        item["content"] for item in messages if item["role"] == "system"
    )
    assert "Fresh web search results" in system_text
    assert "https://example.com/x" in system_text


# ── A failed model still returns the search evidence ────────────────────


class _FakeStream:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_lines(self):
        return iter(self._lines)


def test_timeout_after_a_search_returns_its_sources(monkeypatch):
    calls = {"count": 0}

    def stream(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return _FakeStream(
                [
                    json.dumps(
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "function": {
                                            "name": "search_web",
                                            "arguments": {"query": "America 2026"},
                                        },
                                    }
                                ]
                            },
                            "done": True,
                        }
                    )
                ]
            )
        raise httpx.TimeoutException("no data")

    monkeypatch.setattr(ai_engine.httpx, "stream", stream)
    monkeypatch.setattr(
        ai_engine,
        "execute_tool_sync",
        lambda name, args, context: (
            "[search] Relevant web search passages:\n"
            "1. America in 2026: An event happened "
            "(source: https://example.com/a)\n"
            "2. Second report: More detail "
            "(source: https://example.com/b)\n"
            "Question: America 2026"
        ),
    )

    context = {}
    text = "".join(
        ai_engine.AIEngine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "what happened in America in 2026"}],
            context,
        )
    )

    assert "https://example.com/a" in text
    assert "https://example.com/b" in text
    assert "America in 2026" in text
    assert "took too long" not in text
    assert context["_tools_used"] == ["search_web"]


def test_grounded_passages_survive_a_model_timeout(monkeypatch):
    def stream(*args, **kwargs):
        raise httpx.TimeoutException("no data")

    monkeypatch.setattr(ai_engine.httpx, "stream", stream)

    messages = [
        {"role": "system", "content": "base prompt"},
        {
            "role": "system",
            "content": (
                "Fresh web search results for this question are below.\n"
                "1. America in 2026: A fact (source: https://example.com/z)\n"
                "Question: America 2026"
            ),
        },
        {"role": "user", "content": "what happened in America in 2026"},
    ]

    text = "".join(
        ai_engine.AIEngine()._call_ollama_simple_stream(messages)
    )

    assert "https://example.com/z" in text
    assert "took too long" not in text


def test_timeout_without_a_search_keeps_the_plain_message(monkeypatch):
    def stream(*args, **kwargs):
        raise httpx.TimeoutException("no data")

    monkeypatch.setattr(ai_engine.httpx, "stream", stream)

    text = "".join(
        ai_engine.AIEngine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "hello"}], {}
        )
    )

    assert "took too long" in text
    assert "http" not in text
