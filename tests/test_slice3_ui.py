"""Slice 3/4 frontend wiring, checked against the real files.

The chat page is nonce-only CSP. These tests deliberately assert that the
new controls are plain elements with addEventListener, not inline
handlers, and that the escaping helpers still contain real HTML entities.
"""

import os


ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_cache_bust_and_new_sidebar_controls():
    html = _read("frontend", "index.html")
    assert '/static/style.css?v=20261130ae' in html
    assert '/static/app.js?v=20261130ae' in html
    for element_id in (
        'id="knowledge-btn"',
        'id="knowledge-modal"',
        'id="knowledge-list"',
        'id="admin-section"',
        'id="admin-btn"',
        'id="admin-modal"',
        'id="admin-content"',
        'data-admin-tab="overview"',
        'data-admin-tab="users"',
        'data-admin-tab="invites"',
        'data-admin-tab="knowledge"',
        'data-admin-tab="audit"',
    ):
        assert element_id in html
    # The admin link must start hidden; only a server-supplied role shows it.
    assert 'class="sidebar-section hidden" id="admin-section"' in html


def test_frontend_uses_listeners_not_inline_handlers():
    html = _read("frontend", "index.html")
    assert "onclick=" not in html
    assert "onerror=" not in html
    assert 'style="' not in html

    js = _read("frontend", "app.js")
    assert 'getElementById("knowledge-btn").addEventListener' not in js
    assert 'if (knowledgeBtn) knowledgeBtn.addEventListener("click", openKnowledgeViewer);' in js
    assert 'if (adminBtn) adminBtn.addEventListener("click", openAdminConsole);' in js
    assert 'button.addEventListener("click", () => setAdminTab(button.dataset.adminTab));' in js
    # Follow-ups fill the composer but never call sendMessage themselves.
    assert 'input.value = suggestion;' in js


def test_answer_receipts_are_built_with_safe_dom_calls():
    js = _read("frontend", "app.js")
    for marker in (
        "function addAnswerMeta(wrapper, meta)",
        "function ensureSourceBadge(wrapper, source)",
        "className = \"answer-receipts\"",
        "className = \"source-chip\"",
        "className = \"follow-up-btn\"",
        "link.rel = \"noopener noreferrer\"",
        "addAnswerMeta(assistantWrapper, doneInfo)",
    ):
        assert marker in js
    # Escaping must not have been decoded back into raw characters.
    assert '.replace(/&/g, "&amp;")' in js
    assert '.replace(/</g, "&lt;")' in js
    assert '.replace(/>/g, "&gt;")' in js
    assert '.replace(/"/g, "&quot;")' in js


def test_message_actions_use_inline_svg_not_emoji():
    """Feedback and message actions are inline SVG, not emoji glyphs.

    The emoji were inconsistent across devices and looked like a chat demo.
    The icons are drawn with createElementNS from a fixed path table, so no
    model or user text can reach the markup.
    """
    js = _read("frontend", "app.js")

    assert "const ICON_PATHS = {" in js
    for icon in ("copy:", "thumbsUp:", "refresh:", "pencil:"):
        assert icon in js, icon
    assert "function createIcon(" in js
    assert "function createActionButton(" in js
    assert "document.createElementNS(SVG_NS" in js
    # The old emoji must not come back.
    assert "\U0001F44D" not in js
    assert "\U0001F44E" not in js

    css = _read("frontend", "style.css")
    assert ".msg-action svg" in css
    assert ".msg-action-label" in css
    assert ".feedback-btn.feedback-down svg" in css


def test_admin_and_knowledge_styles_exist():
    css = _read("frontend", "style.css")
    for selector in (
        ".answer-receipts",
        ".source-chip",
        ".follow-up-btn",
        ".knowledge-entry",
        ".admin-tabs",
        ".admin-stats",
        ".invite-result",
        ".modal-wide",
    ):
        assert selector in css
