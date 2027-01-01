# 🧠 Tests for refresh token rotation and reuse detection.
# Ensures refresh tokens are rotated on use and reuse is detected.
#
# Tier 3: the browser's copy now lives in an HttpOnly cookie. Tests read
# it from the client's cookie jar and replay old values through the body
# fallback — an explicitly supplied body token deliberately wins over the
# cookie, or reuse detection could never fire.

from fastapi.testclient import TestClient
import time

COOKIE = "cybertob_refresh"


def test_refresh_rotates_token(client: TestClient):
    """Using a refresh token should issue a NEW refresh token (rotation)."""
    # Sign up and login - password must be at least 12 chars
    client.post("/signup", json={"username": "rotuser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "rotuser", "password": "password1234"})
    assert login_res.status_code == 200
    old_refresh = client.cookies.get(COOKIE)
    assert old_refresh

    # Use the cookie (normal browser path)
    refresh_res = client.post("/refresh")
    assert refresh_res.status_code == 200
    new_tokens = refresh_res.json()

    # Should get new access token
    assert "access_token" in new_tokens

    # Should get a NEW refresh cookie (rotation) - the key assertion
    new_refresh = client.cookies.get(COOKIE)
    assert new_refresh
    assert new_refresh != old_refresh
    assert "refresh_token" not in new_tokens

    # Old refresh token should now be invalid (revoked)
    reuse_res = client.post("/refresh", json={"refresh_token": old_refresh})
    assert reuse_res.status_code == 401
    assert "reuse detected" in reuse_res.json()["detail"].lower()


def test_refresh_reuse_detection_revokes_all_tokens(client: TestClient):
    """Reusing a revoked refresh token should revoke ALL user's tokens."""
    # Sign up and login
    client.post("/signup", json={"username": "reuseuser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "reuseuser", "password": "password1234"})
    assert login_res.status_code == 200
    refresh_token = client.cookies.get(COOKIE)

    # First use - rotates
    refresh_res = client.post("/refresh")
    assert refresh_res.status_code == 200
    new_refresh = client.cookies.get(COOKIE)
    assert new_refresh != refresh_token

    # Second use of ORIGINAL token - should detect reuse
    reuse_res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert reuse_res.status_code == 401
    assert "reuse detected" in reuse_res.json()["detail"].lower()

    # The NEW refresh token should ALSO be revoked now
    new_reuse_res = client.post("/refresh", json={"refresh_token": new_refresh})
    assert new_reuse_res.status_code == 401


def test_refresh_token_cannot_be_used_twice(client: TestClient):
    """A refresh token can only be used once."""
    client.post("/signup", json={"username": "onceuser", "password": "password1234"})
    client.post("/login", json={"username": "onceuser", "password": "password1234"})
    refresh_token = client.cookies.get(COOKIE)

    # First use works
    r1 = client.post("/refresh")
    assert r1.status_code == 200

    # Second use of the same token fails
    r2 = client.post("/refresh", json={"refresh_token": refresh_token})
    assert r2.status_code == 401


def test_access_token_rejected_by_refresh_endpoint(client: TestClient):
    """Access tokens should not work at /refresh endpoint."""
    client.post("/signup", json={"username": "acctest", "password": "password1234"})
    login_res = client.post("/login", json={"username": "acctest", "password": "password1234"})
    tokens = login_res.json()
    access_token = tokens["access_token"]

    # A valid refresh cookie is present too; the body token takes priority
    # and must still be rejected because it is an access token, not a
    # refresh token.
    res = client.post("/refresh", json={"refresh_token": access_token})
    assert res.status_code == 401


def test_refresh_token_expired_is_rejected(client: TestClient):
    """Expired refresh tokens should be rejected."""
    from backend.core.auth import create_refresh_token
    from datetime import timedelta
    import jwt
    from backend.core.config import SECRET_KEY, ALGORITHM

    # Manually create an expired refresh token
    expired_token = jwt.encode(
        {
            "user_id": "expireduser",
            "type": "refresh",
            "exp": time.time() - 3600,  # 1 hour ago
            "jti": "expired-jti",
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )

    res = client.post("/refresh", json={"refresh_token": expired_token})
    assert res.status_code == 401


def test_invalid_refresh_token_rejected(client: TestClient):
    """Invalid/tampered refresh tokens should be rejected."""
    res = client.post("/refresh", json={"refresh_token": "not.a.valid.token"})
    assert res.status_code == 401


def test_malformed_refresh_token_rejected(client: TestClient):
    """Malformed refresh tokens should be rejected."""
    res = client.post("/refresh", json={"refresh_token": "malformed"})
    assert res.status_code == 401


def test_logout_revokes_refresh_tokens(client: TestClient):
    """Test that we can revoke all tokens for a user (simulating logout)."""
    from backend.core.auth import revoke_all_refresh_tokens

    client.post("/signup", json={"username": "logoutuser", "password": "password1234"})
    client.post("/login", json={"username": "logoutuser", "password": "password1234"})
    refresh_token = client.cookies.get(COOKIE)

    # Revoke all tokens (simulating logout)
    revoke_all_refresh_tokens("logoutuser")

    # Refresh should now fail
    res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert res.status_code == 401


def test_refresh_response_rotates_cookie_only(client: TestClient):
    """Refresh returns a new access token and rotates the cookie only."""
    client.post("/signup", json={"username": "respuser", "password": "password1234"})
    client.post("/login", json={"username": "respuser", "password": "password1234"})
    old_refresh = client.cookies.get(COOKIE)

    refresh_res = client.post("/refresh")
    assert refresh_res.status_code == 200
    data = refresh_res.json()

    # The browser gets the access token in JSON; the refresh token is only
    # ever visible to the browser as an HttpOnly cookie.
    assert "access_token" in data
    assert "refresh_token" not in data
    assert data["token_type"] == "bearer"
    assert data["username"] == "respuser"

    new_refresh = client.cookies.get(COOKIE)
    assert new_refresh
    assert new_refresh != old_refresh
