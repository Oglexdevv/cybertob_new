# 🧠 Tests for web search + caching. These run WITHOUT a real SearXNG
# instance configured (the test environment never sets SEARXNG_URL), so
# they specifically confirm: caching read/write works correctly, and
# everything degrades gracefully with a clear message when search isn't
# configured — rather than crashing.
# Testing against a LIVE SearXNG instance happens on the real machine once a
# URL is added to .env.

from backend.core.search_cache import get_cached_results, save_cached_results


def _signup_and_login(client, username="searchuser"):
    client.post("/signup", json={"username": username, "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": username, "password": "a_valid_password_123"})
    return res.json()["access_token"]


# ── Cache mechanics (using fake results, no real API call) ──

def test_cache_miss_returns_none():
    assert get_cached_results("a totally novel query that was never cached") is None

def test_cache_write_then_read():
    fake_results = [{"title": "Test", "snippet": "A test result", "url": "https://example.com"}]
    save_cached_results("unique test query 12345", fake_results)
    cached = get_cached_results("unique test query 12345")
    assert cached == fake_results

def test_cache_lookup_is_case_and_whitespace_insensitive():
    fake_results = [{"title": "T", "snippet": "S", "url": "https://x.com"}]
    save_cached_results("  Greek   Passport  Rules  ", fake_results)
    # A differently-cased, differently-spaced version of the same query
    # should still hit the same cache entry.
    cached = get_cached_results("greek passport rules")
    assert cached == fake_results


# ── Full /chat flow with search, no API key configured ──

def test_chat_search_without_api_key_degrades_gracefully(client):
    token = _signup_and_login(client, "searchuser1")
    res = client.post(
        "/chat",
        json={"message": "search for the current pope"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    # Should NOT crash — should explain search isn't available right now.
    assert "search" in res.json()["response"].lower()

def test_chat_stream_search_without_api_key_degrades_gracefully(client):
    token = _signup_and_login(client, "searchuser2")
    res = client.post(
        "/chat/stream",
        json={"message": "look up the current pope"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    assert "search" in res.text.lower()

def test_normal_chat_unaffected_by_search_feature(client):
    token = _signup_and_login(client, "searchuser3")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "hello"}, headers=headers)
    assert res.status_code == 200
    assert "Cybertob" in res.json()["response"]


# ── Daily search quota protection ──

def test_quota_starts_available():
    from backend.core.search_quota import quota_available, get_today_count
    # Fresh test DB each run (see conftest.py) — should start at 0 used.
    assert get_today_count() == 0
    assert quota_available() is True

def test_quota_increments_and_eventually_blocks():
    from backend.core.search_quota import (
        quota_available, increment_today_count, get_today_count
    )
    from backend.core.config import SEARCH_DAILY_LIMIT

    start_count = get_today_count()
    for _ in range(SEARCH_DAILY_LIMIT - start_count):
        assert quota_available() is True
        increment_today_count()

    # Now at the limit — quota should be exhausted.
    assert get_today_count() == SEARCH_DAILY_LIMIT
    assert quota_available() is False

def test_chat_search_respects_exhausted_quota(client):
    from backend.core.search_quota import increment_today_count
    from backend.core.config import SEARCH_DAILY_LIMIT

    # Manually exhaust today's quota.
    for _ in range(SEARCH_DAILY_LIMIT):
        increment_today_count()

    client.post("/signup", json={"username": "quotauser", "password": "a_valid_password_123"})
    login = client.post("/login", json={"username": "quotauser", "password": "a_valid_password_123"})
    token = login.json()["access_token"]

    res = client.post(
        "/chat",
        json={"message": "search for something totally new and uncached"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    assert "search limit" in res.json()["response"].lower()

def test_cache_hit_does_not_consume_quota(client):
    from backend.core.search_cache import save_cached_results
    from backend.core.search_quota import get_today_count

    # Pre-populate the cache so this query is a guaranteed cache hit.
    save_cached_results(
        "quota test cached query",
        [{"title": "T", "snippet": "S", "url": "https://x.com"}],
    )
    before = get_today_count()

    client.post("/signup", json={"username": "quotauser2", "password": "a_valid_password_123"})
    login = client.post("/login", json={"username": "quotauser2", "password": "a_valid_password_123"})
    token = login.json()["access_token"]

    client.post(
        "/chat",
        json={"message": "search for quota test cached query"},
        headers={"Authorization": f"Bearer {token}"},
    )

    after = get_today_count()
    # A cache hit should NOT increment the quota counter.
    assert after == before