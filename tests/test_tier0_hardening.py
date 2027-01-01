# 🧠 Tier 0 hardening regression tests
#
# These lock in the fixes made during the 2026-10-31 security pass, so a
# future edit cannot silently undo them:
#   1. API docs/schema are not publicly served.
#   2. Chat message content never reaches the logs — not even on the
#      "AI returned nothing" failure path, which used to dump the whole
#      user message into cybertob.log.
#   3. DEBUG defaults to off, so HSTS stays on and the CSP never offers
#      http://localhost as a connect source in production.

import backend.core.brain as brain
import backend.core.config as config


class _SilentAI:
    """Stand-in for AIEngine that returns no response.

    This is exactly the failure path that previously logged the user's
    message verbatim (``{message!r}``) into the rotating log file.
    """

    def generate(self, message, context):
        return None

    def generate_stream(self, message, context):
        return iter(())


def test_api_documentation_is_not_public(client):
    """/docs, /redoc and /openapi.json must all be disabled."""
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_debug_defaults_to_off():
    """A missing/typo'd DEBUG must not silently re-enable debug mode."""
    assert config.DEBUG is False


def test_hsts_present_in_production_mode(client):
    """HSTS must be sent whenever DEBUG is off."""
    res = client.get("/")
    hsts = res.headers.get("Strict-Transport-Security", "")
    assert "max-age=31536000" in hsts
    assert "includeSubDomains" in hsts


def test_csp_has_no_localhost_in_production_mode(client):
    """Production CSP must not offer localhost as a connect source."""
    csp = client.get("/").headers["Content-Security-Policy"]
    assert "localhost" not in csp
    assert "127.0.0.1" not in csp


def test_fallback_log_never_contains_message_content(monkeypatch):
    """The no-response path must log length, never the message text."""
    captured = []

    def fake_log(line, level="info"):
        captured.append(line)

    monkeypatch.setattr(brain, "log", fake_log)
    monkeypatch.setattr(brain, "AIEngine", _SilentAI)

    canary = "CANARY-tier0-7f3d9b-private-user-message"
    brain.generate_response(canary, "tier0-log-user")

    assert captured, "expected the no-response path to log something"
    assert all(canary not in line for line in captured), captured


def test_streaming_fallback_log_never_contains_message_content(monkeypatch):
    """Same guarantee for the streaming path."""
    captured = []
    monkeypatch.setattr(
        brain, "log", lambda line, level="info": captured.append(line)
    )
    monkeypatch.setattr(brain, "AIEngine", _SilentAI)

    canary = "CANARY-tier0-stream-1a2b3c-private-user-message"
    chunks = list(brain.generate_response_stream(canary, "tier0-log-user-stream"))

    assert chunks, "expected a fallback reply"
    assert all(canary not in line for line in captured), captured
