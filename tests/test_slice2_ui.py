"""Regression tests for the Slice 2 interface.

These assert the shipped page and script, not a screenshot. The owner is
non-technical: a chat list that silently disappears, a "New chat" button
with no handler, or a Regenerate button that would duplicate history are
all failures he cannot debug from a browser.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
INDEX = FRONTEND / "index.html"
SCRIPT = FRONTEND / "app.js"
STYLE = FRONTEND / "style.css"


def _served_html(client) -> str:
    response = client.get("/")
    assert response.status_code == 200
    return response.text


def test_served_page_has_conversation_and_memory_controls(client):
    html = _served_html(client)

    assert 'id="new-chat-btn"' in html
    assert 'id="thread-search"' in html
    assert 'id="thread-list"' in html
    assert 'id="memory-btn"' in html
    assert 'id="memory-modal"' in html
    assert 'id="memory-list"' in html
    # Both new modals must be body-level so they work while the drawer is
    # closed on a phone.
    assert html.index('id="memory-modal"') > html.index('id="chat-view"')


def test_slice2_markup_adds_no_inline_handlers_or_styles(client):
    html = _served_html(client)

    assert "onclick=" not in html
    assert "onerror=" not in html
    assert ' style="' not in html


def test_script_uses_owner_scoped_thread_endpoints():
    js = SCRIPT.read_text(encoding="utf-8")

    assert '"/chat/conversations"' in js
    assert '"/chat/conversations/" + conversationId + "/messages"' in js
    assert '"/chat/conversations/" + conversationId + "/rename"' in js
    assert 'apiFetch("/chat/conversations/" + conversationId' in js
    assert 'apiFetch("/account/memory")' in js
    assert 'apiFetch("/account/memory/" + memoryId' in js


def test_send_and_regenerate_keep_server_history_intact():
    js = SCRIPT.read_text(encoding="utf-8")

    # A new turn must name its thread explicitly; otherwise the backend
    # would fall back to the legacy thread.
    assert "conversation_id: conversationId" in js
    # Regenerate must send the original user message's ID, not append a
    # second copy of the same user turn.
    assert "regenerate_from_message_id = regenerateFromMessageId" in js
    assert "regenerateFromMessageId: context.userMessageId" in js
    assert 'data.type === "done"' in js
    # The only assistant-HTML insertion point stays the escaped renderer.
    assert "bubble.innerHTML = renderMarkdownLite(text)" in js


def test_thread_and_memory_styles_exist():
    css = STYLE.read_text(encoding="utf-8")

    for selector in (
        ".thread-list",
        ".thread-item",
        ".thread-title",
        ".thread-meta",
        ".memory-list",
        ".memory-item",
        ".memory-key",
        ".memory-value",
    ):
        assert selector in css, selector
    # The sidebar must scroll once it holds chats, files, sessions and
    # security, or the footer (logout) becomes unreachable on a laptop.
    assert "overflow-y: auto" in css
