"""Regression tests for the Slice 1 frontend polish.

These are deliberately about the *served* page and the shipped script, not
about a screenshot: the owner cannot debug a page that silently lost its
logout button or started trusting model output as HTML.

What is covered:
  * the mobile drawer exists and keeps logout reachable on a phone;
  * the password reveal and caps-lock hint exist;
  * example prompts and the stop button exist;
  * the page still has no inline handlers or style attributes (CSP);
  * the Markdown renderer escapes HTML first and refuses unsafe links.

The renderer checks execute the real functions from frontend/app.js under
Node. If Node is not installed the Python-only checks still run and the
renderer test is skipped with a clear reason.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
INDEX = FRONTEND / "index.html"
STYLE = FRONTEND / "style.css"
SCRIPT = FRONTEND / "app.js"


def _served_html(client) -> str:
    response = client.get("/")
    assert response.status_code == 200
    return response.text


# ── Markup ──────────────────────────────────────────────────────────────

def test_served_page_has_mobile_drawer(client):
    html = _served_html(client)

    assert 'id="sidebar"' in html
    assert 'id="menu-btn"' in html
    assert 'id="sidebar-close"' in html
    assert 'id="drawer-backdrop"' in html
    assert 'aria-controls="sidebar"' in html
    assert 'aria-expanded="false"' in html


def test_served_page_has_login_helpers(client):
    html = _served_html(client)

    assert 'id="toggle-password"' in html
    assert 'aria-pressed="false"' in html
    assert 'id="caps-hint"' in html
    # The hint must not be announced until Caps Lock is actually on.
    assert 'class="hint caps-hint hidden"' in html


def test_served_page_has_stop_and_prompts(client):
    html = _served_html(client)

    assert 'id="stop-btn"' in html
    assert html.count('data-prompt=') >= 4
    assert 'class="example-prompts"' in html


def test_served_page_still_has_no_inline_handlers_or_styles(client):
    """Slice 1 must not undo the nonce-only CSP work."""
    html = _served_html(client)

    assert "onclick=" not in html
    assert "onerror=" not in html
    assert "javascript:" not in html
    # style="..." attributes are what forced 'unsafe-inline' before.
    assert ' style="' not in html


def test_mobile_styles_do_not_hide_the_logout_control():
    css = STYLE.read_text(encoding="utf-8")

    # The old mobile rule hid .sidebar-footer (which holds logout).
    assert ".sidebar-section, .sidebar-footer { display: none; }" not in css
    assert ".sidebar.open" in css
    assert "transform: translateX(-102%)" in css
    assert ".drawer-backdrop" in css


def test_mobile_example_prompts_stay_legible():
    """The phone empty-state cards used to collapse into one broken row."""
    css = STYLE.read_text(encoding="utf-8")

    # The rule that folded title + description into a single 30px column.
    assert ".example-prompt { grid-template-rows: auto; text-align: left; }" not in css
    assert ".example-icon { grid-row: 1; }" not in css
    assert ".example-sub { font-size: 10.5px; }" not in css
    # Single-column cards with a real icon column and readable text sizes.
    assert "grid-template-columns: 42px 1fr;" in css
    assert ".example-title { font-size: 15px;" in css
    assert ".example-sub { font-size: 13px;" in css


def test_script_has_no_inline_html_handlers():
    js = SCRIPT.read_text(encoding="utf-8")

    # Renderer output is inserted in exactly one place, and that function
    # always escapes first. Inline handlers would need a CSP exemption.
    assert "bubble.innerHTML = renderMarkdownLite(text)" in js
    assert " onclick=" not in js
    assert " onerror=" not in js
    assert "javascript:void" not in js


def test_simplified_sidebar_keeps_logout_and_tucks_destructive_actions():
    """The rail should read as a short, organised list, not a wall of links.

    Destructive account actions live in one collapsed group; log out stays a
    direct footer control so a phone user can always sign out.
    """
    html = INDEX.read_text(encoding="utf-8")

    # Destructive account actions live in the account dropdown; log out
    # stays a direct control so a phone user can always sign out.
    html = INDEX.read_text(encoding="utf-8")

    for element_id in ('id="export-btn"', 'id="clear-all-chats-btn"', 'id="delete-account-btn"', 'id="api-keys-btn"'):
        assert element_id in html
    # Logout is still a direct control in the footer, not behind a disclosure.
    footer = html.split('class="sidebar-footer"')[1]
    assert 'id="username-display"' in footer
    # The headings that repeated the group summaries are gone.
    assert "<h2>Chats</h2>" not in html
    assert "<h2>Admin</h2>" not in html
    # The top bar names the open chat instead of repeating the brand.
    assert 'id="topbar-chat-title"' in html
    assert "Private workspace" not in html.split('class="chat-topbar"')[1].split("</header>")[0]
    js = SCRIPT.read_text(encoding="utf-8")
    assert "function updateTopbarTitle()" in js
    assert "updateTopbarTitle();" in js


# ── Renderer behaviour (real code, run under Node) ──────────────────────

_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");

const source = fs.readFileSync(process.argv[2], "utf8");
const start = source.indexOf("const rawMessageText");
const endMarker = "function setMessageContent";
const end = source.indexOf(endMarker);
if (start < 0 || end < 0) {
  console.error("renderer block not found");
  process.exit(2);
}

// Evaluate only the renderer helpers, not the whole page script.
const sandbox = { WeakMap, String, console };
vm.createContext(sandbox);
vm.runInContext(source.slice(start, end), sandbox);

const render = sandbox.renderMarkdownLite;
const cases = {
  script_tag: render('<script>alert(1)</script>'),
  img_onerror: render('<img src=x onerror="alert(1)">'),
  javascript_link: render('[click](javascript:alert(1))'),
  data_link: render('[click](data:text/html,<script>alert(1)</script>)'),
  protocol_relative: render('[click](//evil.example/x)'),
  safe_link: render('[site](https://example.com/a?b=1&c=2)'),
  bold_list: render('- **one**\n- two'),
  table: render('| a | b |\n| --- | --- |\n| 1 | 2 |'),
  code: render('`<b>x</b>`'),
};

process.stdout.write(JSON.stringify(cases));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_markdown_renderer_escapes_before_formatting(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(_NODE_HARNESS, encoding="utf-8")

    result = subprocess.run(
        ["node", str(harness), str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)

    # Raw HTML from the model must never survive as markup. The text of the
    # tag survives (escaped), which is correct: the user should see what the
    # model wrote, not have it silently deleted.
    assert "<script" not in rendered["script_tag"].lower()
    assert "<img" not in rendered["img_onerror"].lower()
    assert "&lt;script&gt;" in rendered["script_tag"]
    assert "&lt;img" in rendered["img_onerror"]

    # Active URLs are refused; the label stays visible as plain text.
    for key in ("javascript_link", "data_link", "protocol_relative"):
        assert "<a " not in rendered[key], key
        assert "href=" not in rendered[key], key

    # Ordinary formatting still works.
    assert 'href="https://example.com/a?b=1&amp;c=2"' in rendered["safe_link"]
    assert "<strong>one</strong>" in rendered["bold_list"]
    assert "<ul>" in rendered["bold_list"]
    assert "<table>" in rendered["table"]
    assert "<code>&lt;b&gt;x&lt;/b&gt;</code>" in rendered["code"]
