"""Phase 0 hardening regressions.

Covers the small, high-value fixes from the improvement plan:
- proxy-aware client IP for every rate limiter
- authenticated /v1/models and /chat/queue/info
- freshness-aware search cache buckets
- honest weather "feels like"
- legal pages tracking the current frontend asset version
- SQLite WAL mode
"""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

from starlette.datastructures import Headers

import backend.core.client_ip as client_ip
from backend.core.db import get_connection
from backend.routes import legal
from backend.tools import web_search_tool as wst
from backend.tools import weather_tool


# ── Client IP resolution ────────────────────────────────────────────────

def _fake_request(headers, host="127.0.0.1"):
    return SimpleNamespace(headers=Headers(headers), client=SimpleNamespace(host=host))


def test_client_ip_uses_cloudflare_header_when_enabled(monkeypatch):
    monkeypatch.setattr(client_ip, "TRUSTED_PROXY_ENABLED", True)
    request = _fake_request({"CF-Connecting-IP": "203.0.113.9"})
    assert client_ip.get_client_ip(request) == "203.0.113.9"


def test_client_ip_ignores_header_when_disabled(monkeypatch):
    monkeypatch.setattr(client_ip, "TRUSTED_PROXY_ENABLED", False)
    request = _fake_request({"CF-Connecting-IP": "203.0.113.9"})
    assert client_ip.get_client_ip(request) == "127.0.0.1"


def test_client_ip_takes_first_forwarded_value(monkeypatch):
    monkeypatch.setattr(client_ip, "TRUSTED_PROXY_ENABLED", True)
    request = _fake_request({"X-Forwarded-For": "198.51.100.4, 10.0.0.2"})
    assert client_ip.get_client_ip(request) == "198.51.100.4"


# ── Endpoints that must not answer anonymously ──────────────────────────

def test_models_endpoint_requires_auth(client):
    assert client.get("/v1/models").status_code == 401


def test_queue_info_requires_auth(client):
    assert client.get("/chat/queue/info").status_code == 401


# ── Freshness-aware search cache ────────────────────────────────────────

def test_search_cache_buckets_are_separate():
    query = "phase0-cache-bucket-test"
    results = [{"title": "Example", "snippet": "s", "url": "https://example.com"}]
    wst.save_cached_results(query, results, bucket="fresh")

    # The all-time bucket must not see a time-sensitive entry.
    assert wst.get_cached_results(query) is None
    assert wst.get_cached_results(query, bucket="fresh") == results


def test_time_sensitive_search_skips_knowledge_base(monkeypatch):
    called = {"kb": False}

    def fake_kb(query):
        called["kb"] = True
        return {"answer": "stale", "source_urls": []}

    monkeypatch.setattr(wst, "get_knowledge_answer", fake_kb)
    monkeypatch.setattr(wst, "get_cached_results", lambda *a, **k: None)
    monkeypatch.setattr(wst, "quota_available", lambda: False)

    result = asyncio.run(wst.search_web_tool("latest news", time_sensitive=True))
    assert called["kb"] is False
    assert "search limit" in result


def test_time_sensitive_search_does_not_save_knowledge_base(monkeypatch):
    saved = {"kb": False}

    monkeypatch.setattr(wst, "get_knowledge_answer", lambda q: None)
    monkeypatch.setattr(wst, "get_cached_results", lambda *a, **k: None)
    monkeypatch.setattr(wst, "quota_available", lambda: True)
    monkeypatch.setattr(
        wst,
        "search_web",
        lambda query, **kwargs: [
            {"title": "Example", "snippet": "s", "url": "https://example.com"}
        ],
    )
    monkeypatch.setattr(wst, "save_cached_results", lambda *a, **k: None)
    monkeypatch.setattr(wst, "increment_today_count", lambda: None)
    monkeypatch.setattr(wst, "VERIFICATION_ENABLED", True)
    monkeypatch.setattr(wst, "save_verification_result", lambda *a, **k: None)
    monkeypatch.setattr(
        wst, "save_knowledge_answer", lambda *a, **k: saved.__setitem__("kb", True)
    )

    async def fake_verify(answer, query):
        return {
            "enabled": True,
            "overall_confidence": 1.0,
            "overall_status": "verified",
        }

    import backend.core.verification as verification

    monkeypatch.setattr(verification, "verify_claims", fake_verify)

    asyncio.run(wst.search_web_tool("latest news", time_sensitive=True))
    assert saved["kb"] is False


# ── Weather "feels like" ────────────────────────────────────────────────

def test_weather_uses_apparent_temperature(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "current": {
                    "temperature_2m": 30.0,
                    "apparent_temperature": 35.0,
                    "relative_humidity_2m": 40,
                    "pressure_msl": 1010,
                    "weather_code": 0,
                    "wind_speed_10m": 5,
                    "wind_direction_10m": 90,
                }
            }

    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", False)
    monkeypatch.setattr(weather_tool, "geocode_local", lambda q: (1.23, 4.56, "Testville"))
    monkeypatch.setattr(weather_tool, "_weather_cache", {})
    monkeypatch.setattr(weather_tool.httpx, "get", lambda *a, **k: FakeResponse())

    weather = weather_tool.get_weather("Testville")
    assert weather is not None
    assert weather["temperature"] == 30.0
    assert weather["feels_like"] == 35.0
    formatted = weather_tool.format_weather_response(weather)
    assert "feels like 35.0°C" in formatted


def test_weather_hides_feels_like_when_identical():
    formatted = weather_tool.format_weather_response(
        {
            "location": "Testville",
            "temperature": 20.0,
            "feels_like": 20.2,
            "description": "Clear sky",
        }
    )
    assert "feels like" not in formatted
    assert "20.0°C" in formatted


# ── Legal pages use the current frontend asset version ──────────────────

def test_legal_stylesheet_matches_index_version(client):
    index_html = Path("frontend/index.html").read_text(encoding="utf-8")
    match = re.search(r"/static/style\.css\?v=([^\"&]+)", index_html)
    assert match, "index.html must carry a cache-bust version"

    page = client.get("/privacy")
    assert page.status_code == 200
    assert f"/static/style.css?v={match.group(1)}" in page.text
    assert legal._STYLESHEET.endswith(f"?v={match.group(1)}")


# ── SQLite resilience ───────────────────────────────────────────────────

def test_sqlite_wal_mode_enabled():
    conn = get_connection()
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    assert mode.lower() == "wal"
