"""Phase 2B: owner activity view and personal API keys.

These tests cover the two business-facing additions:

* `/admin/activity` gives the owner today's load and per-account usage.
* Personal API keys let a script ask questions without a browser session,
  while staying scoped to chat and model listing.

The key itself is never stored or returned after creation; the tests assert
that the database holds only a keyed hash and that a revoked key stops
working immediately.
"""

import os

from backend.core.db import get_connection
from backend.core.users import set_user_role


PASSWORD = "a_valid_password_123"
ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def _auth(client, username, admin=False):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    if admin:
        assert set_user_role(username, "admin") is True
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _create_key(client, headers, label="Test key"):
    response = client.post(
        "/account/api-keys", json={"label": label}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_api_key_is_shown_once_and_only_a_hash_is_stored(client):
    headers = _auth(client, "phase2b_key_owner")
    created = _create_key(client, headers, "Reporting script")

    key = created["key"]
    record = created["record"]
    assert key.startswith("cyb_")
    assert len(key) > 30
    assert record["prefix"] == key[:12]
    assert record["label"] == "Reporting script"
    assert record["revoked"] is False

    listed = client.get("/account/api-keys", headers=headers)
    assert listed.status_code == 200, listed.text
    body = listed.text
    assert key not in body
    assert "key_hash" not in body
    assert record["prefix"] in body

    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT key_hash, prefix FROM api_keys WHERE username = ?",
            ("phase2b_key_owner",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row[0] != key
    assert len(row[0]) == 64
    assert row[1] == key[:12]


def test_api_key_can_chat_and_list_models_but_not_manage_the_account(client):
    headers = _auth(client, "phase2b_key_worker")
    key = _create_key(client, headers)["key"]
    key_headers = {"Authorization": "Bearer " + key}

    chat = client.post(
        "/chat", json={"message": "hello from a script"}, headers=key_headers
    )
    assert chat.status_code == 200, chat.text
    assert chat.json()["user_id"] == "phase2b_key_worker"

    models = client.get("/v1/models", headers=key_headers)
    assert models.status_code == 200, models.text

    # A key is not a session: account, history and admin routes reject it.
    assert client.get("/account/profile", headers=key_headers).status_code == 401
    assert client.get("/chat/history", headers=key_headers).status_code == 401
    assert client.get("/admin/overview", headers=key_headers).status_code == 401


def test_revoked_api_key_stops_working_immediately(client):
    headers = _auth(client, "phase2b_key_revoke")
    created = _create_key(client, headers)
    key = created["key"]
    key_id = created["record"]["id"]
    key_headers = {"Authorization": "Bearer " + key}

    revoked = client.delete("/account/api-keys/" + str(key_id), headers=headers)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] is True

    assert client.get("/v1/models", headers=key_headers).status_code == 401
    assert (
        client.post(
            "/chat", json={"message": "still there?"}, headers=key_headers
        ).status_code
        == 401
    )
    # Revoking twice is a 404, not a silent success.
    assert (
        client.delete("/account/api-keys/" + str(key_id), headers=headers).status_code
        == 404
    )


def test_api_key_limit_is_enforced(client, monkeypatch):
    import backend.routes.auth as auth_routes

    monkeypatch.setattr(auth_routes, "MAX_API_KEYS_PER_USER", 2)
    headers = _auth(client, "phase2b_key_limit")
    _create_key(client, headers, "first")
    _create_key(client, headers, "second")

    third = client.post(
        "/account/api-keys", json={"label": "third"}, headers=headers
    )
    assert third.status_code == 400, third.text
    assert "at most 2" in third.json()["detail"]


def test_export_includes_key_metadata_and_deletion_removes_keys(client):
    headers = _auth(client, "phase2b_key_export")
    key = _create_key(client, headers, "Export test")["key"]

    export = client.get("/account/export", headers=headers)
    assert export.status_code == 200, export.text
    body = export.text
    assert "api_keys" in export.json()
    assert key not in body
    assert "key_hash" not in body

    deleted = client.delete("/account/delete", headers=headers)
    assert deleted.status_code == 200, deleted.text

    conn = get_connection()
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM api_keys WHERE username = ?",
            ("phase2b_key_export",),
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 0


def test_admin_activity_is_admin_only_and_never_exposes_secrets(client):
    admin = _auth(client, "phase2b_activity_admin", admin=True)
    member = _auth(client, "phase2b_activity_member")
    _create_key(client, member, "member key")

    assert client.get("/admin/activity").status_code == 401
    assert client.get("/admin/activity", headers=member).status_code == 403

    response = client.get("/admin/activity", headers=admin)
    assert response.status_code == 200, response.text
    data = response.json()
    assert {"instance", "accounts", "date"} <= set(data)

    instance = data["instance"]
    for key in (
        "messages_today",
        "global_limit",
        "global_remaining",
        "queue_waiting",
        "queue_processing",
        "active_sessions",
        "active_api_keys",
        "uploads",
        "searches_today",
        "search_limit",
    ):
        assert key in instance

    account = next(
        item for item in data["accounts"] if item["username"] == "phase2b_activity_member"
    )
    for key in (
        "messages_today",
        "daily_limit",
        "remaining_today",
        "active_sessions",
        "active_api_keys",
        "shared_cache_enabled",
        "upload_count",
        "last_login",
    ):
        assert key in account
    assert account["active_api_keys"] == 1
    forbidden = {"password", "totp_secret", "backup_codes", "key_hash", "key"}
    assert not forbidden.intersection(account)
    assert "member key" not in response.text


def test_activity_and_api_key_controls_are_in_the_real_frontend():
    html = _read("frontend", "index.html")
    for marker in (
        'data-admin-tab="activity"',
        'id="api-keys-btn"',
        'id="api-keys-modal"',
        'id="api-key-label"',
        'id="api-key-create"',
        'id="api-key-secret"',
        'id="api-keys-close"',
        '/static/style.css?v=20261130ae',
        '/static/app.js?v=20261130ae',
    ):
        assert marker in html, marker
    assert "onclick=" not in html
    assert 'style="' not in html

    js = _read("frontend", "app.js")
    for marker in (
        "function renderAdminActivity(content)",
        "function openApiKeysModal()",
        "function closeApiKeysModal()",
        "async function createApiKey()",
        "async function revokeApiKey(",
        "let lastApiKeyPlaintext",
        'X-2FA-Required',
    ):
        assert marker in js, marker
    assert "localStorage.setItem" not in js

    css = _read("frontend", "style.css")
    for selector in (".api-key-form", ".api-key-result", ".api-key-item"):
        assert selector in css
