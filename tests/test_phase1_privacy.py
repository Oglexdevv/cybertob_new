"""Phase 1: shared-cache privacy, opt-out, queue and upload limits.

The shared knowledge base is kept only while it cannot identify anyone.
These tests lock in the filter, the per-account switch, the admin purge
and the two hard caps that protect a single laptop serving a beta.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import backend.core.knowledge_base as knowledge_base
import backend.core.config as config
import backend.routes.chat as chat_routes
import backend.routes.upload as upload_routes
from backend.core.shared_cache_policy import is_shareable_query
from backend.core.users import get_shared_cache_enabled
from backend.tools import web_search_tool as wst

PASSWORD = "a_valid_password_123"


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


# ── The personal-query filter ────────────────────────────────────────────

def test_generic_questions_are_shareable():
    for query in (
        "what is the capital of France",
        "best laptop for programming",
        "how does photosynthesis work",
        "who won the 2022 world cup",
    ):
        assert is_shareable_query(query) is True, query


def test_personal_questions_are_not_shareable():
    for query in (
        "what is my ip address",
        "I am looking for my passport number",
        "remind me what I said yesterday",
        "my account details",
        "email me at alex@example.com",
        "call 6900000000 about the booking",
        "what did i ask last time",
    ):
        assert is_shareable_query(query) is False, query


def test_shareable_policy_rejects_empty_queries():
    assert is_shareable_query("") is False
    assert is_shareable_query("   ") is False


# ── Knowledge base never stores or serves personal questions ─────────────

def _insert_knowledge(question, answer="answer", status="verified", confidence=1.0):
    from backend.core.db import get_connection

    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            INSERT INTO knowledge_base (
                query_normalized, answer_text, source_urls, created_at,
                hit_count, verification_status, confidence_score
            ) VALUES (?, ?, '[]', datetime('now'), 1, ?, ?)
            """,
            (question, answer, status, confidence),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def test_personal_question_is_not_saved(monkeypatch):
    monkeypatch.setattr(knowledge_base, "VERIFICATION_ENABLED", False)
    saved, report = knowledge_base.save_knowledge_answer(
        "my home address is 12 Example Street", "text", []
    )
    assert saved is False
    assert report.get("skipped") == "personal_query"
    assert knowledge_base.get_knowledge_answer(
        "my home address is 12 Example Street"
    ) is None


def test_personal_rows_are_hidden_from_the_shared_browser():
    personal = _insert_knowledge("what is my bank balance")
    generic = _insert_knowledge("what is the tallest mountain")

    visible = knowledge_base.list_knowledge_entries(verified_only=False)
    ids = {entry["id"] for entry in visible}
    assert generic in ids
    assert personal not in ids

    admin_view = knowledge_base.list_knowledge_entries(
        verified_only=False, include_personal=True
    )
    assert personal in {entry["id"] for entry in admin_view}


def test_count_respects_the_personal_filter():
    _insert_knowledge("my secret project name")
    before = knowledge_base.count_knowledge_entries(
        verified_only=False, include_personal=False
    )
    with_personal = knowledge_base.count_knowledge_entries(
        verified_only=False, include_personal=True
    )
    assert with_personal >= before


# ── Search tool honours opt-out and the filter ───────────────────────────

def _fake_search_env(monkeypatch):
    calls = {"cache_read": 0, "cache_write": 0, "kb_save": 0}
    monkeypatch.setattr(wst, "get_knowledge_answer", lambda q: None)
    monkeypatch.setattr(
        wst,
        "get_cached_results",
        lambda *a, **k: calls.__setitem__("cache_read", calls["cache_read"] + 1),
    )
    monkeypatch.setattr(
        wst,
        "save_cached_results",
        lambda *a, **k: calls.__setitem__("cache_write", calls["cache_write"] + 1),
    )
    monkeypatch.setattr(wst, "quota_available", lambda: True)
    monkeypatch.setattr(
        wst,
        "search_web",
        lambda query, **kwargs: [
            {"title": "Example", "snippet": "s", "url": "https://example.com"}
        ],
    )
    monkeypatch.setattr(wst, "increment_today_count", lambda: None)
    monkeypatch.setattr(wst, "VERIFICATION_ENABLED", False)
    monkeypatch.setattr(
        wst,
        "save_knowledge_answer",
        lambda *a, **k: calls.__setitem__("kb_save", calls["kb_save"] + 1),
    )
    return calls


def test_opted_out_search_skips_shared_caches(monkeypatch):
    calls = _fake_search_env(monkeypatch)
    import asyncio

    asyncio.run(wst.search_web_tool("best laptop for programming", shared_cache=False))
    assert calls == {"cache_read": 0, "cache_write": 0, "kb_save": 0}


def test_personal_search_skips_shared_caches_even_when_opted_in(monkeypatch):
    calls = _fake_search_env(monkeypatch)
    import asyncio

    asyncio.run(wst.search_web_tool("my bank statement", shared_cache=True))
    assert calls == {"cache_read": 0, "cache_write": 0, "kb_save": 0}


def test_shareable_search_still_uses_the_cache(monkeypatch):
    calls = _fake_search_env(monkeypatch)
    import asyncio

    asyncio.run(wst.search_web_tool("best laptop for programming", shared_cache=True))
    assert calls["cache_read"] == 1
    assert calls["cache_write"] == 1


# ── Per-account preference ───────────────────────────────────────────────

def test_preferences_default_to_on_and_can_be_turned_off(client):
    headers = _auth(client, "phase1_pref_user")

    current = client.get("/account/preferences", headers=headers)
    assert current.status_code == 200, current.text
    # A newly created account has the shared cache on and the Phase 2C
    # welcome guide still pending.
    assert current.json() == {
        "shared_cache_enabled": True,
        "onboarding_seen": False,
    }
    assert get_shared_cache_enabled("phase1_pref_user") is True

    updated = client.put(
        "/account/preferences",
        json={"shared_cache_enabled": False},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json() == {
        "shared_cache_enabled": False,
        "onboarding_seen": False,
    }
    assert get_shared_cache_enabled("phase1_pref_user") is False

    assert client.get("/account/preferences", headers=headers).json() == {
        "shared_cache_enabled": False,
        "onboarding_seen": False,
    }
    assert client.get("/account/preferences").status_code == 401


# ── Admin purge ──────────────────────────────────────────────────────────

def test_admin_can_purge_every_shared_answer(client):
    admin = _auth(client, "phase1_purge_admin")
    from backend.core.users import set_user_role

    assert set_user_role("phase1_purge_admin", "admin") is True
    _insert_knowledge("what is the deepest ocean trench", "Mariana Trench")

    forbidden = client.post("/admin/knowledge/purge", headers=_auth(client, "phase1_not_admin"))
    assert forbidden.status_code == 403

    purged = client.post("/admin/knowledge/purge", headers=admin)
    assert purged.status_code == 200, purged.text
    assert purged.json()["purged"] is True
    assert purged.json()["removed"] >= 1
    assert knowledge_base.count_knowledge_entries(
        verified_only=False, include_personal=True
    ) == 0


# ── Hard caps ────────────────────────────────────────────────────────────

class _FullQueue:
    def get_queue_info(self):
        return {"queued": 99}

    def get_user_status(self, user_id):
        return []


def test_global_queue_cap_returns_a_clear_busy_message(monkeypatch):
    monkeypatch.setattr(chat_routes, "MAX_PENDING_REQUESTS_GLOBAL", 25)
    with pytest.raises(HTTPException) as exc:
        chat_routes._require_queue_room(_FullQueue(), "phase1_queue_user")
    assert exc.value.status_code == 429
    assert "busy" in exc.value.detail.lower()
    assert exc.value.headers.get("Retry-After") == "120"


def test_global_queue_cap_zero_disables_it(monkeypatch):
    monkeypatch.setattr(chat_routes, "MAX_PENDING_REQUESTS_GLOBAL", 0)
    chat_routes._require_queue_room(_FullQueue(), "phase1_queue_user")


def test_upload_cap_rejects_after_the_limit(client, monkeypatch):
    headers = _auth(client, "phase1_upload_user")
    monkeypatch.setattr(upload_routes, "MAX_UPLOADS_PER_USER", 1)

    first = client.post(
        "/upload",
        files={"file": ("one.txt", b"hello", "text/plain")},
        headers=headers,
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/upload",
        files={"file": ("two.txt", b"hello again", "text/plain")},
        headers=headers,
    )
    assert second.status_code == 429, second.text
    assert "limit of 1" in second.json()["detail"]
    assert second.headers.get("X-Upload-Limit") == "1"


def test_access_token_default_is_fifteen_minutes():
    assert config.ACCESS_TOKEN_EXPIRE_MINUTES == 15
