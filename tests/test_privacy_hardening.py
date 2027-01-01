# 🧠 Privacy hardening regression tests (2026-11-01 batch)
#
# Locks in four changes so a future edit cannot quietly undo them:
#   1. User text (search queries, locations, coordinates, fact-check
#      claims) never reaches the log files — only length + a short hash.
#   2. Private/session-bearing responses are marked Cache-Control: no-store.
#   3. COOP/CORP isolate this origin from other sites.
#   4. Audit-log retention prunes old rows without breaking the hash chain.

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import backend.core.audit as audit
import backend.core.verification as verification
import backend.tools.weather_tool as weather_tool
import backend.tools.web_search as web_search
from backend.core.db import get_connection
from backend.core.logger import text_fingerprint


# ── Helpers ──────────────────────────────────────────────────────────────

class _FakeResponse:
    """Minimal httpx.Response stand-in for the tool modules."""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.test/")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                "request failed", request=request, response=response
            )

    def json(self):
        return self._payload


def _capture_log(monkeypatch, module):
    captured = []

    def fake_log(line, level="info"):
        captured.append(line)

    monkeypatch.setattr(module, "log", fake_log)
    return captured


@pytest.fixture(autouse=True)
def _clear_weather_cache():
    weather_tool._weather_cache.clear()
    yield
    weather_tool._weather_cache.clear()


# ── 1. No user text in logs ──────────────────────────────────────────────

def test_text_fingerprint_is_stable_and_one_way():
    first = text_fingerprint("private search phrase")
    second = text_fingerprint("private search phrase")

    assert first == second
    assert first != text_fingerprint("a different phrase")
    assert "private search phrase" not in first
    assert "len=" in first


def test_web_search_unresponsive_log_hides_query(monkeypatch):
    canary = "CANARY-search-unresponsive-4f2a"
    monkeypatch.setattr(web_search, "SEARXNG_URL", "http://searx.test")
    monkeypatch.setattr(
        web_search.httpx,
        "get",
        lambda *a, **k: _FakeResponse(
            {
                "results": [],
                "infoboxes": [],
                "unresponsive_engines": ["google"],
            }
        ),
    )
    captured = _capture_log(monkeypatch, web_search)

    assert web_search.search_web(canary) is None
    assert captured, "expected an unresponsive-engines log line"
    assert all(canary not in line for line in captured), captured


def test_web_search_error_log_hides_query_in_exception_text(monkeypatch):
    canary = "CANARY-search-error-91bc"

    def boom(*args, **kwargs):
        raise httpx.ConnectError(
            f"connection failed: http://searx.test/search?q={canary}"
        )

    monkeypatch.setattr(web_search, "SEARXNG_URL", "http://searx.test")
    monkeypatch.setattr(web_search.httpx, "get", boom)
    captured = _capture_log(monkeypatch, web_search)

    assert web_search.search_web(canary) is None
    assert captured
    assert all(canary not in line for line in captured), captured


def test_weather_local_geocode_miss_log_hides_location(monkeypatch):
    """An unknown place is resolved locally; the miss is fingerprinted."""
    canary = "CANARY-location-7d3e"

    def fail_on_network(*args, **kwargs):
        raise AssertionError("remote geocoding is off by default")

    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", False)
    monkeypatch.setattr(weather_tool.httpx, "get", fail_on_network)
    captured = _capture_log(monkeypatch, weather_tool)

    assert weather_tool._geocode_location(canary) is None
    assert captured
    assert all(canary not in line for line in captured), captured


def test_weather_local_geocode_success_never_logs_the_location(monkeypatch):
    """A successful local lookup needs no network and logs nothing."""
    captured = _capture_log(monkeypatch, weather_tool)

    result = weather_tool._geocode_location("London")

    assert result is not None
    assert "London" in result[2]
    assert captured == []


def test_weather_remote_geocode_failure_log_hides_location(monkeypatch):
    canary = "CANARY-location-7d3e"
    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", True)
    monkeypatch.setattr(
        weather_tool.httpx, "get", lambda *a, **k: _FakeResponse({"results": []})
    )
    captured = _capture_log(monkeypatch, weather_tool)

    assert weather_tool._geocode_location(canary) is None
    assert captured
    assert all(canary not in line for line in captured), captured


def test_weather_remote_geocode_error_log_hides_location_in_url(monkeypatch):
    canary = "CANARY-location-error-55aa"

    def boom(*args, **kwargs):
        raise httpx.ConnectError(
            f"failed: https://geocoding-api.open-meteo.com/v1/search?name={canary}"
        )

    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", True)
    monkeypatch.setattr(weather_tool.httpx, "get", boom)
    captured = _capture_log(monkeypatch, weather_tool)

    assert weather_tool._geocode_location(canary) is None
    assert captured
    assert all(canary not in line for line in captured), captured


def test_weather_cache_logs_do_not_contain_coordinates(monkeypatch):
    captured = _capture_log(monkeypatch, weather_tool)

    weather_tool._set_cached_weather(51.5074, -0.1278, {"temperature": 10})
    assert weather_tool._get_cached_weather(51.5074, -0.1278) is not None

    assert captured
    joined = "\n".join(captured)
    assert "51.5074" not in joined
    assert "-0.1278" not in joined


def test_verification_timeout_log_hides_claim(monkeypatch):
    canary = "CANARY-claim-timeout-0c1d"

    async def fake_wait_for(awaitable, timeout):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(verification.asyncio, "wait_for", fake_wait_for)
    monkeypatch.setattr(verification, "search_web", lambda *a, **k: None)
    captured = _capture_log(monkeypatch, verification)

    result = asyncio.run(verification._search_source_async(canary))

    assert result["error"] == "timeout"
    assert captured
    assert all(canary not in line for line in captured), captured


def test_verification_failure_log_hides_claim_and_exception_text(monkeypatch):
    canary = "CANARY-claim-failure-7e8f"

    def boom(*args, **kwargs):
        raise RuntimeError(f"could not search for {canary}")

    monkeypatch.setattr(verification, "search_web", boom)
    captured = _capture_log(monkeypatch, verification)

    result = asyncio.run(verification._search_source_async(canary))

    assert result["error"] == "RuntimeError"
    assert captured
    assert all(canary not in line for line in captured), captured


# ── 2. Private responses are never cached ────────────────────────────────

_PRIVATE_REQUESTS = [
    ("get", "/"),
    ("post", "/login"),
    ("post", "/refresh"),
    ("post", "/logout"),
    ("post", "/signup"),
    ("post", "/chat"),
    ("post", "/chat/stream"),
    ("get", "/chat/queue/status"),
    ("get", "/account/sessions"),
    ("get", "/account/export"),
    ("get", "/uploads"),
    ("post", "/upload"),
    ("get", "/config"),
]


@pytest.mark.parametrize("method,path", _PRIVATE_REQUESTS)
def test_private_responses_are_no_store(client, method, path):
    response = getattr(client, method)(path)
    values = response.headers.get_list("cache-control")

    assert values == ["no-store"], f"{method.upper()} {path}: {values}"


def test_static_assets_are_not_marked_no_store(client):
    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert "no-store" not in response.headers.get("cache-control", "")


# ── 3. Cross-origin isolation headers ────────────────────────────────────

@pytest.mark.parametrize("path", ["/", "/health", "/config", "/static/app.js"])
def test_cross_origin_isolation_headers(client, path):
    response = client.get(path)

    assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"


def test_cors_preflight_still_gets_isolation_headers(client):
    response = client.options(
        "/chat",
        headers={
            "Origin": "http://localhost:5500",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type,Authorization",
        },
    )

    assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"


# ── 4. Audit-log retention ───────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _clean_audit_tables():
    for table in ("audit_log", "audit_retention_state"):
        conn = get_connection()
        conn.execute(f"DELETE FROM {table}")
        conn.commit()
        conn.close()
    yield
    for table in ("audit_log", "audit_retention_state"):
        conn = get_connection()
        conn.execute(f"DELETE FROM {table}")
        conn.commit()
        conn.close()


def _write_event_at(monkeypatch, when, event_type="test.retention"):
    class _FrozenDateTime:
        @classmethod
        def now(cls, tz=None):
            return when

    monkeypatch.setattr(audit, "datetime", _FrozenDateTime)
    return audit.audit_event(event_type, username="retention-user")


def _restore_real_clock(monkeypatch):
    monkeypatch.setattr(audit, "datetime", datetime)


def test_cleanup_prunes_only_old_entries_and_keeps_chain_valid(monkeypatch):
    now = datetime.now(timezone.utc)
    old_ids = [
        _write_event_at(monkeypatch, now - timedelta(days=days))
        for days in (200, 150, 100)
    ]
    recent_ids = [
        _write_event_at(monkeypatch, now - timedelta(days=days))
        for days in (10, 1)
    ]
    _restore_real_clock(monkeypatch)

    assert audit.cleanup_old_audit_events(90) == 3

    remaining = audit.get_audit_events(limit=10)
    assert {event["id"] for event in remaining} == set(recent_ids)

    result = audit.verify_audit_chain()
    assert result["valid"] is True
    assert result["checked"] == 2
    assert result["retention_checkpoint"] == old_ids[-1]

    # New entries keep chaining from the retained window.
    audit.audit_event("test.after_prune", username="retention-user")
    assert audit.verify_audit_chain()["valid"] is True


def test_tampering_inside_retained_window_is_still_detected(monkeypatch):
    now = datetime.now(timezone.utc)
    _write_event_at(monkeypatch, now - timedelta(days=200))
    recent_id = _write_event_at(monkeypatch, now - timedelta(days=1))
    _restore_real_clock(monkeypatch)

    assert audit.cleanup_old_audit_events(90) == 1

    conn = get_connection()
    conn.execute(
        "UPDATE audit_log SET outcome = 'blocked' WHERE id = ?", (recent_id,)
    )
    conn.commit()
    conn.close()

    result = audit.verify_audit_chain()
    assert result["valid"] is False
    assert result["broken_at"] == recent_id


def test_retention_zero_disables_pruning(monkeypatch):
    now = datetime.now(timezone.utc)
    _write_event_at(monkeypatch, now - timedelta(days=365))
    _restore_real_clock(monkeypatch)

    assert audit.cleanup_old_audit_events(0) == 0
    assert audit.get_audit_event_count() == 1


def test_cleanup_leaves_recent_entries_untouched(monkeypatch):
    now = datetime.now(timezone.utc)
    _write_event_at(monkeypatch, now - timedelta(days=5))
    _restore_real_clock(monkeypatch)

    assert audit.cleanup_old_audit_events(90) == 0
    assert audit.get_audit_event_count() == 1


def test_pruning_a_legacy_unchained_row_keeps_chain_verifiable(monkeypatch):
    old_time = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()

    conn = get_connection()
    conn.execute(
        """
        INSERT INTO audit_log
            (event_type, username, ip_address, outcome, details, created_at, prev_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("test.legacy", "legacy-user", None, "success", "{}", old_time, None),
    )
    conn.commit()
    conn.close()

    # This event chains from the legacy row's NULL hash.
    audit.audit_event("test.after_legacy", username="legacy-user")

    assert audit.cleanup_old_audit_events(90) == 1

    result = audit.verify_audit_chain()
    assert result["valid"] is True
    assert result["checked"] == 1


def test_chain_verification_skips_only_leading_legacy_rows():
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    for _ in range(2):
        conn.execute(
            """
            INSERT INTO audit_log
                (event_type, username, ip_address, outcome, details, created_at, prev_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("test.legacy", "legacy-user", None, "success", "{}", now, None),
        )
    conn.commit()
    conn.close()

    audit.audit_event("test.hashed", username="legacy-user")

    result = audit.verify_audit_chain()
    assert result["valid"] is True
    assert result["checked"] == 1
    assert result["legacy_rows_skipped"] == 2


def test_nulling_a_hashed_middle_row_is_detected():
    audit.audit_event("test.first", username="retention-user")
    middle_id = audit.audit_event("test.second", username="retention-user")
    audit.audit_event("test.third", username="retention-user")

    conn = get_connection()
    conn.execute("UPDATE audit_log SET prev_hash = NULL WHERE id = ?", (middle_id,))
    conn.commit()
    conn.close()

    result = audit.verify_audit_chain()
    assert result["valid"] is False
    assert result["broken_at"] == middle_id


def test_concurrent_audit_writes_keep_the_chain_valid():
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda i: audit.audit_event(
                    f"test.concurrent.{i}", username="retention-user"
                ),
                range(40),
            )
        )

    result = audit.verify_audit_chain()
    assert result["valid"] is True
    assert result["checked"] == 40


def test_rows_behind_the_retention_checkpoint_are_rejected(monkeypatch):
    now = datetime.now(timezone.utc)
    old_id = _write_event_at(monkeypatch, now - timedelta(days=200))
    _write_event_at(monkeypatch, now - timedelta(days=1))
    _restore_real_clock(monkeypatch)

    assert audit.cleanup_old_audit_events(90) == 1

    # Simulate a row inserted behind the checkpoint (outside the normal
    # append path). It must not be silently ignored.
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO audit_log
            (id, event_type, username, ip_address, outcome, details, created_at, prev_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (old_id, "test.injected", "attacker", None, "success", "{}", now.isoformat(), None),
    )
    conn.commit()
    conn.close()

    result = audit.verify_audit_chain()
    assert result["valid"] is False
    assert result["reason"] == "rows_before_retention_checkpoint"
