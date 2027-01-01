# 🧠 Tier 2 hardening regression tests
#
# Tier 2 removed 'unsafe-inline' from the root page's script-src, which is
# what stops an HTML-injection bug from running injected JavaScript. That
# only works while the frontend really has no inline scripts and no inline
# on* handlers. These tests fail if either one comes back, and they also
# guard the nonce plumbing: the nonce in the CSP header must appear on the
# served <script>/<link> tags and must change on every request.

import os
import re
from html.parser import HTMLParser

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_FRONTEND_DIR = os.path.join(_PROJECT_ROOT, "frontend")

_INLINE_HANDLER_RE = re.compile(
    r"\son(?:click|dblclick|change|submit|input|load|error|focus|blur|"
    r"keydown|keyup|keypress|mouseover|mouseout|mousedown|mouseup|"
    r"pointerdown|pointerup|touchstart|touchend)\s*=",
    re.IGNORECASE,
)


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))


def _tags(html: str):
    collector = _TagCollector()
    collector.feed(html)
    return collector.tags


def _read_frontend(name: str) -> str:
    with open(os.path.join(_FRONTEND_DIR, name), "r", encoding="utf-8") as handle:
        return handle.read()


def _csp_nonce(response) -> str:
    csp = response.headers["Content-Security-Policy"]
    return csp.split("'nonce-", 1)[1].split("'", 1)[0]


# ── The frontend source must stay free of inline script ─────────────────

def test_index_html_has_no_inline_event_handlers():
    offenders = [
        (tag, name)
        for tag, attrs in _tags(_read_frontend("index.html"))
        for name, _value in attrs
        if name.lower().startswith("on")
    ]
    assert offenders == [], f"inline event handlers found: {offenders}"


def test_index_html_has_no_inline_script_blocks():
    inline_blocks = [
        attrs
        for tag, attrs in _tags(_read_frontend("index.html"))
        if tag == "script" and not any(name == "src" for name, _ in attrs)
    ]
    assert inline_blocks == [], f"inline <script> blocks found: {inline_blocks}"


def test_app_js_generates_no_inline_event_handlers():
    source = _read_frontend("app.js")
    found = _INLINE_HANDLER_RE.findall(source)
    assert found == [], f"generated inline handlers found: {found}"


def test_app_js_has_no_eval_or_function_constructor():
    source = _read_frontend("app.js")
    assert "eval(" not in source
    assert "new Function" not in source


def test_dynamic_action_buttons_use_event_listeners():
    """The delete-upload and revoke-session buttons must bind listeners."""
    source = _read_frontend("app.js")
    assert 'data-action="delete-upload"' in source
    assert 'setAttribute("data-action", "revoke-session")' in source
    assert "deleteButton.addEventListener" in source
    assert "revokeButton.addEventListener" in source


# ── The served page and its CSP ─────────────────────────────────────────

def test_served_root_html_has_no_inline_handlers(client):
    response = client.get("/")
    html = response.text

    offenders = [
        (tag, name)
        for tag, attrs in _tags(html)
        for name, _value in attrs
        if name.lower().startswith("on")
    ]
    assert offenders == []
    assert "onclick=" not in html


def test_root_script_src_is_nonce_only(client):
    csp = client.get("/").headers["Content-Security-Policy"]
    script_src = next(
        part.strip()
        for part in csp.split(";")
        if part.strip().startswith("script-src")
    )

    assert "'unsafe-inline'" not in script_src
    assert "'unsafe-eval'" not in script_src
    assert "'nonce-" in script_src


def test_nonce_changes_on_every_request(client):
    first = _csp_nonce(client.get("/"))
    second = _csp_nonce(client.get("/"))
    assert first
    assert first != second


# ── Container exposure ───────────────────────────────────────────────────

def test_searxng_is_published_on_loopback_only():
    """SearXNG must not be reachable from the local network.

    Docker publishes a bare "8080:8080" mapping on 0.0.0.0, which turns an
    unauthenticated search proxy into a LAN service (hotel/coffee-shop
    Wi-Fi). Binding to 127.0.0.1 keeps the backend working while making
    the port unreachable from other devices.
    """
    compose_path = os.path.join(_PROJECT_ROOT, "docker-compose.yml")
    with open(compose_path, "r", encoding="utf-8") as handle:
        compose = handle.read()

    assert '"8080:8080"' not in compose
    assert "0.0.0.0:8080" not in compose
    assert "127.0.0.1:8080:8080" in compose
