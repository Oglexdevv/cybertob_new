"""Tier 2 privacy/legal tests: published pages, retention, deletion, export."""

from datetime import datetime, timedelta, timezone

from backend.core.db import get_connection
from backend.core.retention import (
    cleanup_expired_search_cache,
    cleanup_knowledge_base,
    cleanup_message_usage,
    cleanup_verification_results,
)

PASSWORD = "a_valid_password_123"


def _signup_and_login(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    res = client.post("/login", json={"username": username, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _insert_retention_rows(prefix: str, now: datetime):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO search_cache (query_normalized, results_json, created_at) "
            "VALUES (?, ?, ?)",
            (prefix + "-search-old", "[]", (now - timedelta(hours=25)).isoformat()),
        )
        cursor.execute(
            "INSERT INTO search_cache (query_normalized, results_json, created_at) "
            "VALUES (?, ?, ?)",
            (prefix + "-search-fresh", "[]", (now - timedelta(hours=1)).isoformat()),
        )
        cursor.execute(
            "INSERT INTO knowledge_base "
            "(query_normalized, answer_text, source_urls, created_at) "
            "VALUES (?, ?, ?, ?)",
            (prefix + "-kb-old", "old", "[]", (now - timedelta(days=100)).isoformat()),
        )
        cursor.execute(
            "INSERT INTO knowledge_base "
            "(query_normalized, answer_text, source_urls, created_at) "
            "VALUES (?, ?, ?, ?)",
            (prefix + "-kb-fresh", "new", "[]", (now - timedelta(days=1)).isoformat()),
        )
        cursor.execute(
            "INSERT INTO verification_results "
            "(query_normalized, claim_text, created_at) VALUES (?, ?, ?)",
            (prefix + "-verify-old", "old claim", (now - timedelta(days=100)).isoformat()),
        )
        cursor.execute(
            "INSERT INTO verification_results "
            "(query_normalized, claim_text, created_at) VALUES (?, ?, ?)",
            (prefix + "-verify-fresh", "new claim", (now - timedelta(days=1)).isoformat()),
        )
        cursor.execute(
            "INSERT OR REPLACE INTO message_usage (usage_date, username, count) "
            "VALUES (?, ?, 1)",
            ((now - timedelta(days=40)).date().isoformat(), prefix),
        )
        cursor.execute(
            "INSERT OR REPLACE INTO message_usage (usage_date, username, count) "
            "VALUES (?, ?, 1)",
            (now.date().isoformat(), prefix),
        )
        conn.commit()
    finally:
        conn.close()


def _count(sql, params=()):
    conn = get_connection()
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def test_legal_pages_are_public_and_not_drafts(client):
    for path, title in (("/privacy", "Privacy Policy"), ("/terms", "Terms of Service")):
        res = client.get(path)
        assert res.status_code == 200, res.text
        assert "text/html" in res.headers["content-type"]
        assert title in res.text
        assert "draft" not in res.text.lower()
        csp = res.headers.get("content-security-policy", "")
        assert "nonce-" in csp
        assert "unsafe-inline" not in csp
        assert res.headers.get("cache-control") == "public, max-age=3600"


def test_legal_pages_cover_the_beta_and_the_data_rights(client):
    privacy = client.get("/privacy").text
    terms = client.get("/terms").text

    assert "18" in terms
    assert "90 days" in privacy
    assert "14 days" in privacy
    assert "Export my data" in privacy
    assert "Delete account" in privacy
    # The beta publishes a named controller and contact address, not a
    # generic "private channel" line with no recipient.
    assert "CyberLex" in privacy
    assert "alexdev.greek@gmail.com" in privacy
    assert "alexdev.greek@gmail.com" in terms
    assert "security@" not in privacy
    assert "security@" not in terms
    # The old draft advertised a paid cloud tier that does not exist.
    assert "monthly subscription" not in terms.lower()
    assert "one-time license" not in terms.lower()


def test_auth_screen_links_to_the_legal_pages(client):
    res = client.get("/")
    assert res.status_code == 200
    assert 'href="/privacy"' in res.text
    assert 'href="/terms"' in res.text


def test_legal_pages_do_not_publish_an_attack_map(client):
    """The public pages must not name infrastructure vendors, the operator's
    country, or the exact security implementation.

    Naming the registrar, the code host or the CDN invites targeted
    phishing and account-takeover attempts. Publishing crypto primitives,
    cookie names, the session cookie or the deployment shape is free
    reconnaissance. The privacy story itself (what is collected, why,
    retention and rights) must stay, so this test blocks only operational
    and identifying detail.
    """
    privacy = client.get("/privacy").text
    terms = client.get("/terms").text

    operational_detail = (
        "security@",
        "Namecheap",
        "GitHub",
        "Cloudflare",
        "SearXNG",
        "Open-Meteo",
        "Ollama",
        "bcrypt",
        "ChromaDB",
        "loopback",
        "HttpOnly",
        "SameSite",
        "localhost",
        "127.0.0.1",
        "uvicorn",
        "SQLite",
        "Fernet",
        "pip-audit",
        "cybertob_refresh",
        "__cf_bm",
        "cf_clearance",
        "Turnstile",
        "Greece",
        "Hellenic",
        "Kifissias",
        "dpa.gr",
    )
    for page_name, page in (("privacy", privacy), ("terms", terms)):
        for term in operational_detail:
            assert term not in page, (
                f"{page_name} page publishes operational detail: {term}"
            )


def test_export_includes_usage_and_security_events(client):
    username = "tier2exportuser"
    token = _signup_and_login(client, username)
    headers = {"Authorization": f"Bearer {token}"}
    chat = client.post("/chat", json={"message": "hello"}, headers=headers)
    assert chat.status_code == 200, chat.text

    res = client.get("/account/export", headers=headers)
    assert res.status_code == 200, res.text
    data = res.json()

    assert data["username"] == username
    assert any(
        row["count"] >= 1 for row in data["message_usage"]
    ), data["message_usage"]
    event_types = {row["event"] for row in data["security_events"]}
    assert "auth.signup.success" in event_types or "auth.login.success" in event_types
    assert "auth.signup.success" in event_types
    assert "auth.login.success" in event_types


def test_account_deletion_removes_usage_and_invite_link(client):
    username = "tier2deleteuser"
    token = _signup_and_login(client, username)
    headers = {"Authorization": f"Bearer {token}"}

    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO message_usage (usage_date, username, count) "
            "VALUES (date('now'), ?, 3)",
            (username,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO invite_codes (code_hash, note, used_by) VALUES (?, ?, ?)",
            ("tier2-invite-hash", "beta - " + username, username),
        )
        conn.commit()
    finally:
        conn.close()

    res = client.delete("/account/delete", headers=headers)
    assert res.status_code == 200, res.text

    assert _count(
        "SELECT COUNT(*) FROM message_usage WHERE username = ?", (username,)
    ) == 0
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT used_by, note FROM invite_codes WHERE code_hash = ?",
            ("tier2-invite-hash",),
        ).fetchone()
    finally:
        conn.close()
    assert row == (None, "")


def test_retention_cleanup_prunes_only_old_rows(client):
    now = datetime.now(timezone.utc)
    prefix = "tier2-retention"
    _insert_retention_rows(prefix, now)

    assert cleanup_expired_search_cache(hours=24, now=now) >= 1
    assert cleanup_knowledge_base(days=90, now=now) >= 1
    assert cleanup_verification_results(days=90, now=now) >= 1
    assert cleanup_message_usage(days=35, now=now) >= 1

    for key, table, column in (
        (prefix + "-search-old", "search_cache", "query_normalized"),
        (prefix + "-kb-old", "knowledge_base", "query_normalized"),
        (prefix + "-verify-old", "verification_results", "query_normalized"),
    ):
        assert _count(
            f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (key,)
        ) == 0

    for key, table, column in (
        (prefix + "-search-fresh", "search_cache", "query_normalized"),
        (prefix + "-kb-fresh", "knowledge_base", "query_normalized"),
        (prefix + "-verify-fresh", "verification_results", "query_normalized"),
    ):
        assert _count(
            f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (key,)
        ) == 1

    assert _count(
        "SELECT COUNT(*) FROM message_usage WHERE username = ?", (prefix,)
    ) == 1
