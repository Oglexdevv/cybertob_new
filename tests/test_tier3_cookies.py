# 🧠 Tier 3 hardening regression tests
#
# These lock in the move away from localStorage:
#   1. The refresh token is delivered only as an HttpOnly, SameSite=Strict,
#      host-only cookie — never in a JSON response body.
#   2. /refresh works from the cookie with no request body and rotates it.
#   3. /logout with no body revokes the cookie's token and clears it.
#   4. A cross-site Origin / Sec-Fetch-Site is rejected (CSRF defence in
#      depth on top of SameSite=Strict).
#   5. The frontend never writes tokens to localStorage and sends
#      credentials with every auth request.

import os

import backend.routes.auth as auth_routes

COOKIE = "cybertob_refresh"
PASSWORD = "a_valid_password_123"
_FRONTEND_APP_JS = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "frontend", "app.js")
)


def _signup_and_login(client, username, password=PASSWORD, headers=None):
    client.post("/signup", json={"username": username, "password": password})
    return client.post(
        "/login",
        json={"username": username, "password": password},
        headers=headers or {},
    )


def _set_cookie_headers(res):
    return "\n".join(res.headers.get_list("set-cookie")).lower()


# ── Cookie shape ─────────────────────────────────────────────────────────

def test_login_sets_httponly_strict_host_only_cookie(client):
    res = _signup_and_login(client, "tier3shape")
    assert res.status_code == 200, res.text

    headers = _set_cookie_headers(res)
    assert f"{COOKIE}=" in headers
    assert "httponly" in headers
    assert "samesite=strict" in headers
    assert "path=/" in headers
    assert "domain=" not in headers  # host-only: api.cybertob.com, not *.cybertob.com
    assert "max-age=604800" in headers  # REFRESH_TOKEN_EXPIRE_DAYS = 7

    body = res.json()
    assert "refresh_token" not in body
    assert body["username"] == "tier3shape"
    assert body["access_token"]


def test_secure_flag_follows_config_and_local_origin(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "REFRESH_COOKIE_SECURE", True)

    # Non-local host (TestClient's default "testserver") must be Secure.
    remote = _signup_and_login(client, "tier3secure")
    assert "secure" in _set_cookie_headers(remote)

    # A genuine loopback request on http://localhost must still work, so
    # Secure is dropped there even though the flag is on.
    local = _signup_and_login(
        client, "tier3local", headers={"host": "localhost:8000"}
    )
    assert "secure" not in _set_cookie_headers(local)


# ── Cookie-based refresh / logout ────────────────────────────────────────

def test_refresh_uses_cookie_without_request_body(client):
    _signup_and_login(client, "tier3refresh")
    old_cookie = client.cookies.get(COOKIE)
    assert old_cookie

    res = client.post("/refresh")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["username"] == "tier3refresh"
    assert body["access_token"]
    assert "refresh_token" not in body

    new_cookie = client.cookies.get(COOKIE)
    assert new_cookie
    assert new_cookie != old_cookie


def test_logout_without_body_revokes_and_clears_cookie(client):
    _signup_and_login(client, "tier3logout")
    token = client.cookies.get(COOKIE)
    assert token

    res = client.post("/logout")
    assert res.status_code == 200
    assert not client.cookies.get(COOKIE)

    # The revoked token cannot mint a new access token, even when replayed
    # explicitly through the legacy body field.
    res = client.post("/refresh", json={"refresh_token": token})
    assert res.status_code == 401


# ── CSRF guard ───────────────────────────────────────────────────────────

def test_cross_site_origin_is_rejected(client):
    _signup_and_login(client, "tier3csrf")
    assert client.cookies.get(COOKIE)

    evil = {"Origin": "https://evil.example"}
    assert client.post("/refresh", headers=evil).status_code == 403
    assert client.post("/logout", headers=evil).status_code == 403

    # The legitimate cookie was not consumed by the rejected calls.
    assert client.post("/refresh").status_code == 200


def test_cross_site_fetch_metadata_is_rejected(client):
    _signup_and_login(client, "tier3fetchsite")
    res = client.post("/refresh", headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403


def test_login_rejects_cross_site_origin(client):
    client.post("/signup", json={"username": "tier3loginorigin", "password": PASSWORD})
    res = client.post(
        "/login",
        json={"username": "tier3loginorigin", "password": PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert res.status_code == 403
    assert not client.cookies.get(COOKIE)


def test_own_origin_is_accepted(client):
    _signup_and_login(client, "tier3ownorigin")
    res = client.post("/refresh", headers={"Origin": "https://cybertob.com"})
    assert res.status_code == 200


# ── Frontend must never persist credentials ──────────────────────────────

def test_frontend_does_not_store_tokens_in_localstorage():
    with open(_FRONTEND_APP_JS, "r", encoding="utf-8") as handle:
        js = handle.read()

    assert "localStorage.setItem" not in js
    assert 'localStorage.getItem("cybertob_access")' not in js
    assert 'localStorage.getItem("cybertob_user")' not in js
    assert "data.refresh_token" not in js
    assert "refreshToken" not in js

    # Every credential-bearing call must opt in to cookies.
    assert js.count('credentials: "include"') >= 5


def test_frontend_bootstraps_from_cookie_only():
    with open(_FRONTEND_APP_JS, "r", encoding="utf-8") as handle:
        js = handle.read()

    # Startup must try the cookie (refresh) before showing the chat view,
    # rather than trusting a stored access token.
    assert "bootstrapSession" in js
    assert "await tryRefresh()" in js
    assert "localStorage.getItem(\"cybertob_access\")" not in js
