"""Reliability: streams stay alive, failures are named honestly.

The beta runs on one laptop through a tunnel. A model that thinks for a
while, restarts, or disappears must not leave the browser staring at a
spinner, and a half-finished answer must never look complete. These tests
lock in the heartbeat, the terminal error events, the single retry, the
plain-language messages and the length-limit notice.
"""

import asyncio
import json
import shutil
import subprocess
from queue import Queue

import httpx
import pytest

import backend.core.ai_engine as ai_engine
import backend.core.brain as brain
import backend.routes.chat as chat_routes


# ── SSE stream: heartbeats and honest endings ────────────────────────────

class _FakeRequest:
    def __init__(self):
        self.chunk_queue = Queue()


class _FakeQueue:
    def __init__(self, request=None, status="processing"):
        self._requests = {} if request is None else {"req-1": request}
        self._status = status

    def get_status_dict(self, request_id):
        if request_id not in self._requests:
            return None
        return {
            "request_id": request_id,
            "status": self._status,
            "position": 0,
            "estimated_wait_seconds": 0,
        }


def _collect(generator):
    async def runner():
        return [event async for event in generator]

    return asyncio.run(runner())


def _events(raw_events):
    parsed = []
    for raw in raw_events:
        assert raw.startswith("data: "), raw
        parsed.append(json.loads(raw[len("data: "):].strip()))
    return parsed


def test_silent_generation_sends_heartbeats_then_an_honest_error(monkeypatch):
    monkeypatch.setattr(chat_routes, "_STREAM_CHUNK_WAIT_SECONDS", 0.02)
    monkeypatch.setattr(chat_routes, "_STREAM_MAX_SILENCE_SECONDS", 0.05)

    events = _events(
        _collect(chat_routes._stream_from_queue(_FakeQueue(_FakeRequest()), "req-1", "user"))
    )
    kinds = [event["type"] for event in events]
    assert "heartbeat" in kinds
    assert kinds[-1] == "error"
    assert "taking too long" in events[-1]["message"]


def test_a_vanished_request_ends_with_an_error_not_silence():
    events = _events(
        _collect(chat_routes._stream_from_queue(_FakeQueue(), "req-1", "user"))
    )
    assert events[-1]["type"] == "error"
    assert "ask again" in events[-1]["message"]


def test_a_normal_stream_still_delivers_the_answer_and_source():
    request = _FakeRequest()
    request.chunk_queue.put("Hello")
    request.chunk_queue.put(("__SOURCE__", "chat"))
    request.chunk_queue.put(("__DONE__", {"conversation_id": 3}))
    request.chunk_queue.put("__STREAM_COMPLETE__")

    events = _events(
        _collect(
            chat_routes._stream_from_queue(_FakeQueue(request), "req-1", "user")
        )
    )
    kinds = [event["type"] for event in events]
    assert kinds[0] == "chunk"
    assert "source" in kinds
    assert "done" in kinds
    assert events[-1]["type"] == "done"


# ── Model failures: plain language, one retry, no duplication ────────────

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


def _engine():
    return ai_engine.AIEngine(model="qwen2.5:7b")


def test_connection_failure_is_retried_once_then_explained_plainly(monkeypatch):
    calls = {"count": 0}

    def failing_stream(*args, **kwargs):
        calls["count"] += 1
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(ai_engine.httpx, "stream", failing_stream)
    monkeypatch.setattr(ai_engine.time, "sleep", lambda seconds: None)

    chunks = list(
        _engine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "hello"}], {}
        )
    )
    text = "".join(chunks)
    assert calls["count"] == 2
    assert "can't reach its local model" in text
    assert "Ollama" not in text


def test_a_missing_model_is_named_as_missing(monkeypatch):
    def missing_model(*args, **kwargs):
        request = httpx.Request("POST", "http://localhost:11434/api/chat")
        response = httpx.Response(404, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)

    monkeypatch.setattr(ai_engine.httpx, "stream", missing_model)

    chunks = list(
        _engine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "hello"}], {}
        )
    )
    text = "".join(chunks)
    assert "isn't available" in text
    assert "Ollama" not in text


def test_a_failure_after_partial_output_does_not_duplicate_text(monkeypatch):
    calls = {"count": 0}

    def stream_with_partial_then_failure(*args, **kwargs):
        calls["count"] += 1

        def lines():
            yield json.dumps({"message": {"content": "Hel"}, "done": False})
            yield json.dumps({"message": {"content": "lo"}, "done": False})
            raise httpx.ConnectError("connection dropped")

        return _FakeStream(lines())

    monkeypatch.setattr(
        ai_engine.httpx, "stream", stream_with_partial_then_failure
    )

    chunks = list(
        _engine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "hello"}], {}
        )
    )
    assert calls["count"] == 1
    assert "".join(chunks).count("Hello") == 1
    assert "can't reach its local model" in chunks[-1]


def test_length_limited_answer_says_so(monkeypatch):
    lines = [
        json.dumps({"message": {"content": "A long answer"}, "done": False}),
        json.dumps(
            {"message": {"content": ""}, "done": True, "done_reason": "length"}
        ),
    ]
    monkeypatch.setattr(
        ai_engine.httpx, "stream", lambda *args, **kwargs: _FakeStream(lines)
    )

    chunks = list(
        _engine()._call_ollama_with_tools_stream(
            [{"role": "user", "content": "explain everything"}], {}
        )
    )
    text = "".join(chunks)
    assert "A long answer" in text
    assert "length limit" in text


def test_empty_answer_uses_an_honest_fallback():
    assert "couldn't finish that answer" in brain._FALLBACK_REPLY
    assert "Ollama" not in brain._FALLBACK_REPLY


# ── Frontend guards ──────────────────────────────────────────────────────

def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def test_frontend_marks_a_cut_off_answer_instead_of_pretending():
    app_js = _read("frontend/app.js")
    assert "stream-cutoff" in app_js
    assert "connection ended before this answer finished" in app_js
    assert 'data.type === "heartbeat"' in app_js
    assert "No response received." not in app_js
    # A partial answer plus an error event keeps the partial text.
    assert 'setMessageContent(bubble, accumulated + "\\n\\n⚠ " + data.message)' in app_js

    style_css = _read("frontend/style.css")
    assert ".stream-cutoff" in style_css


def test_frontend_recovers_an_answer_saved_after_a_dropped_connection():
    app_js = _read("frontend/app.js")

    # A failure before the first token used to leave only "Connection
    # lost. Please try again." even though the server had stored the reply.
    assert "recoverLostAnswer" in app_js
    assert "async function findSavedTurn" in app_js
    assert "Checking whether the answer was saved" in app_js
    assert "LOST_ANSWER_MAX_WAIT_MS = 45000" in app_js

    # The stored turn is rendered by reopening the thread from the
    # database, so the optimistic user bubble is never duplicated.
    assert "await openConversation(conversationId)" in app_js

    # A new question, another chat, or a new chat cancels stale polling.
    assert "answerRecoveryToken += 1" in app_js

    # Recovery must not run for Regenerate: the old answer is still in the
    # thread and would be mistaken for the replacement.
    assert "!regenerateFromMessageId" in app_js

    # Only turns newer than the last one on screen can be the lost answer.
    assert "Number(message.id) <= sinceMessageId" in app_js


# ── Recovery matching (real code, run under Node) ────────────────────────

_RECOVERY_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const source = fs.readFileSync(process.argv[2], "utf8");
const start = source.indexOf("const LOST_ANSWER_POLL_MS");
const end = source.indexOf("async function recoverLostAnswer");
if (start < 0 || end < 0) {
  console.error("recovery block not found");
  process.exit(2);
}

let messages = [];
const sandbox = {
  console,
  setTimeout,
  document: { querySelectorAll: () => [] },
  apiFetch: async () => ({ ok: true, json: async () => ({ messages }) }),
};
vm.createContext(sandbox);
vm.runInContext(source.slice(start, end), sandbox);

(async () => {
  const results = {};

  // The previous turn is the same text, and nothing newer exists: the
  // recovery must not resurrect that older answer.
  messages = [
    { id: 10, role: "user", content: "yo" },
    { id: 11, role: "assistant", content: "old answer" },
  ];
  results.older_identical = await sandbox.findSavedTurn(7, 11, "yo");

  // The new question was stored, the model is still running.
  messages.push({ id: 12, role: "user", content: "yo" });
  results.pending = await sandbox.findSavedTurn(7, 11, "yo");

  // The answer arrived after the browser gave up.
  messages.push({ id: 13, role: "assistant", content: "new answer" });
  results.recovered = await sandbox.findSavedTurn(7, 11, "yo");

  // A different newer question is not this turn.
  messages = [
    { id: 20, role: "user", content: "hi" },
    { id: 21, role: "assistant", content: "hello" },
    { id: 22, role: "user", content: "different" },
  ];
  results.different_text = await sandbox.findSavedTurn(7, 21, "hi");

  process.stdout.write(JSON.stringify(results));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_recovery_only_matches_the_turn_that_was_just_sent(tmp_path):
    harness = tmp_path / "recovery.js"
    harness.write_text(_RECOVERY_HARNESS, encoding="utf-8")

    result = subprocess.run(
        ["node", str(harness), "frontend/app.js"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    results = json.loads(result.stdout)

    # An old identical question is not the new one.
    assert results["older_identical"] is None
    # A stored question without an answer yet is "keep waiting".
    assert results["pending"]["assistant"] is None
    # The stored answer is found and rendered.
    assert results["recovered"]["assistant"]["content"] == "new answer"
    # A different question never claims the lost answer.
    assert results["different_text"] is None
