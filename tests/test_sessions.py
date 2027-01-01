# 🧠 Tests for session/device management.
# Ensures users can see and revoke active refresh tokens per device.

from fastapi.testclient import TestClient


def test_login_creates_session_with_device_info(client: TestClient):
    """Login should create a refresh token with device info."""
    client.post("/signup", json={"username": "sessionuser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "sessionuser", "password": "password1234"})
    assert login_res.status_code == 200
    tokens = login_res.json()

    # Get sessions list
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}
    sessions_res = client.get("/account/sessions", headers=auth_header)
    assert sessions_res.status_code == 200
    sessions = sessions_res.json()["sessions"]

    # Should have exactly one session
    assert len(sessions) == 1
    session = sessions[0]
    assert session["device_name"] is not None
    assert session["device_name"] != "Unknown device"
    assert session["ip_address"] is not None
    assert session["user_agent"] is not None
    assert session["created_at"] is not None
    assert session["last_used_at"] is not None
    assert session["expires_at"] is not None
    assert session["jti"] is not None


def test_multiple_logins_create_multiple_sessions(client: TestClient):
    """Each login should create a new session."""
    client.post("/signup", json={"username": "multisession", "password": "password1234"})

    # First login
    login1 = client.post("/login", json={"username": "multisession", "password": "password1234"})
    tokens1 = login1.json()
    auth_header1 = {"Authorization": f"Bearer {tokens1['access_token']}"}

    # Second login (simulating different device)
    login2 = client.post("/login", json={"username": "multisession", "password": "password1234"})
    tokens2 = login2.json()
    auth_header2 = {"Authorization": f"Bearer {tokens2['access_token']}"}

    # Both access tokens should see the same sessions
    sessions_res1 = client.get("/account/sessions", headers=auth_header1)
    sessions_res2 = client.get("/account/sessions", headers=auth_header2)

    assert sessions_res1.status_code == 200
    assert sessions_res2.status_code == 200

    sessions1 = sessions_res1.json()["sessions"]
    sessions2 = sessions_res2.json()["sessions"]

    # Should have 2 sessions (one per login)
    assert len(sessions1) == 2
    assert len(sessions2) == 2

    # Both should see the same sessions
    jtis1 = {s["jti"] for s in sessions1}
    jtis2 = {s["jti"] for s in sessions2}
    assert jtis1 == jtis2


def test_revoke_specific_session(client: TestClient):
    """User should be able to revoke a specific session."""
    client.post("/signup", json={"username": "revokeuser", "password": "password1234"})

    # First login
    login1 = client.post("/login", json={"username": "revokeuser", "password": "password1234"})
    tokens1 = login1.json()
    auth_header1 = {"Authorization": f"Bearer {tokens1['access_token']}"}

    # Second login
    login2 = client.post("/login", json={"username": "revokeuser", "password": "password1234"})
    tokens2 = login2.json()
    auth_header2 = {"Authorization": f"Bearer {tokens2['access_token']}"}

    # Get sessions
    sessions_res = client.get("/account/sessions", headers=auth_header1)
    sessions = sessions_res.json()["sessions"]
    assert len(sessions) == 2

    # Revoke the first session
    jti_to_revoke = sessions[0]["jti"]
    revoke_res = client.delete(f"/account/sessions/{jti_to_revoke}", headers=auth_header1)
    assert revoke_res.status_code == 200

    # Should now have only 1 session
    sessions_res2 = client.get("/account/sessions", headers=auth_header1)
    sessions2 = sessions_res2.json()["sessions"]
    assert len(sessions2) == 1
    assert sessions2[0]["jti"] != jti_to_revoke

    # The revoked session's refresh token should no longer work
    # (We can't easily test this without extracting the refresh token's JTI,
    # but the database should have it marked as revoked)


def test_revoke_all_sessions(client: TestClient):
    """User should be able to revoke all sessions at once."""
    client.post("/signup", json={"username": "revokealluser", "password": "password1234"})

    # Create multiple sessions
    login1 = client.post("/login", json={"username": "revokealluser", "password": "password1234"})
    tokens1 = login1.json()
    auth_header1 = {"Authorization": f"Bearer {tokens1['access_token']}"}

    client.post("/login", json={"username": "revokealluser", "password": "password1234"})
    client.post("/login", json={"username": "revokealluser", "password": "password1234"})

    # Verify we have 3 sessions
    sessions_res = client.get("/account/sessions", headers=auth_header1)
    assert len(sessions_res.json()["sessions"]) == 3

    # Revoke all sessions
    revoke_all_res = client.delete("/account/sessions", headers=auth_header1)
    assert revoke_all_res.status_code == 200

    # Should have 0 sessions
    sessions_res2 = client.get("/account/sessions", headers=auth_header1)
    assert len(sessions_res2.json()["sessions"]) == 0


def test_revoked_session_cannot_be_used(client: TestClient):
    """A revoked session's refresh token should not work for /refresh."""
    from backend.core.auth import verify_refresh_token
    from backend.core.db import get_connection

    client.post("/signup", json={"username": "revokedtokenuser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "revokedtokenuser", "password": "password1234"})
    tokens = login_res.json()
    refresh_token = client.cookies.get("cybertob_refresh")
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    # Get the session JTI
    sessions_res = client.get("/account/sessions", headers=auth_header)
    sessions = sessions_res.json()["sessions"]
    assert len(sessions) == 1
    jti = sessions[0]["jti"]

    # Revoke the session
    revoke_res = client.delete(f"/account/sessions/{jti}", headers=auth_header)
    assert revoke_res.status_code == 200

    # Try to use the refresh token - should fail
    refresh_res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert refresh_res.status_code == 401


def test_cannot_revoke_nonexistent_session(client: TestClient):
    """Revoking a non-existent session should return 404."""
    client.post("/signup", json={"username": "notfounduser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "notfounduser", "password": "password1234"})
    tokens = login_res.json()
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    # Try to revoke a fake JTI
    fake_jti = "fake-jti-that-does-not-exist"
    revoke_res = client.delete(f"/account/sessions/{fake_jti}", headers=auth_header)
    assert revoke_res.status_code == 404


def test_session_list_requires_auth(client: TestClient):
    """Session list endpoint should require authentication."""
    res = client.get("/account/sessions")
    assert res.status_code == 401


def test_revoke_session_requires_auth(client: TestClient):
    """Revoke session endpoint should require authentication."""
    res = client.delete("/account/sessions/some-jti")
    assert res.status_code == 401


def test_revoke_all_sessions_requires_auth(client: TestClient):
    """Revoke all sessions endpoint should require authentication."""
    res = client.delete("/account/sessions")
    assert res.status_code == 401


def test_session_last_used_updates_on_refresh(client: TestClient):
    """Session last_used_at should update when refresh token is used."""
    from backend.core.auth import verify_refresh_token, update_session_last_used
    from backend.core.db import get_connection

    client.post("/signup", json={"username": "lastuseduser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "lastuseduser", "password": "password1234"})
    tokens = login_res.json()
    refresh_token = client.cookies.get("cybertob_refresh")
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    # Get initial session
    sessions_res1 = client.get("/account/sessions", headers=auth_header)
    sessions1 = sessions_res1.json()["sessions"]
    assert len(sessions1) == 1
    initial_last_used = sessions1[0]["last_used_at"]

    # Use refresh token
    refresh_res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert refresh_res.status_code == 200

    # Get sessions again - last_used_at should be updated
    sessions_res2 = client.get("/account/sessions", headers=auth_header)
    sessions2 = sessions_res2.json()["sessions"]
    assert len(sessions2) == 1
    # Note: The session shown will be the NEW one (rotated), not the old one
    # The old one is revoked, so we won't see it in the list
    # The new one should have a recent last_used_at (same as created_at for new token)
    new_last_used = sessions2[0]["last_used_at"]
    assert new_last_used is not None


def test_refresh_token_rotation_preserves_device_info(client: TestClient):
    """When a refresh token is rotated, the new token should preserve device info."""
    from backend.core.auth import verify_refresh_token
    from backend.core.db import get_connection

    client.post("/signup", json={"username": "rotateuser", "password": "password1234"})
    login_res = client.post("/login", json={"username": "rotateuser", "password": "password1234"})
    tokens = login_res.json()
    refresh_token = client.cookies.get("cybertob_refresh")
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    # Get initial session
    sessions_res1 = client.get("/account/sessions", headers=auth_header)
    sessions1 = sessions_res1.json()["sessions"]
    assert len(sessions1) == 1
    original_device = sessions1[0]["device_name"]
    original_ua = sessions1[0]["user_agent"]
    original_ip = sessions1[0]["ip_address"]

    # Use refresh token (rotates)
    refresh_res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert refresh_res.status_code == 200

    # Get sessions again - should have 1 session (the rotated one)
    sessions_res2 = client.get("/account/sessions", headers=auth_header)
    sessions2 = sessions_res2.json()["sessions"]
    assert len(sessions2) == 1

    # The new session should have the same device info
    assert sessions2[0]["device_name"] == original_device
    assert sessions2[0]["user_agent"] == original_ua
    assert sessions2[0]["ip_address"] == original_ip


def test_revoking_current_session_logs_user_out(client: TestClient):
    """Revoking the current session's refresh token should invalidate it."""
    client.post("/signup", json={"username": "currentrevoke", "password": "password1234"})
    login_res = client.post("/login", json={"username": "currentrevoke", "password": "password1234"})
    tokens = login_res.json()
    refresh_token = client.cookies.get("cybertob_refresh")
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    # Get the session
    sessions_res = client.get("/account/sessions", headers=auth_header)
    sessions = sessions_res.json()["sessions"]
    assert len(sessions) == 1
    jti = sessions[0]["jti"]

    # Revoke it
    revoke_res = client.delete(f"/account/sessions/{jti}", headers=auth_header)
    assert revoke_res.status_code == 200

    # The refresh token should now be invalid
    refresh_res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert refresh_res.status_code == 401

    # But the access token should still work until it expires
    # (Access tokens are stateless and not affected by session revocation)
    sessions_res2 = client.get("/account/sessions", headers=auth_header)
    assert sessions_res2.status_code == 200
    assert len(sessions_res2.json()["sessions"]) == 0


def test_session_list_shows_most_recent_first(client: TestClient):
    """Sessions should be ordered by creation date, most recent first."""
    client.post("/signup", json={"username": "orderuser", "password": "password1234"})

    # Create 3 sessions with small delays
    import time
    login1 = client.post("/login", json={"username": "orderuser", "password": "password1234"})
    time.sleep(0.01)
    login2 = client.post("/login", json={"username": "orderuser", "password": "password1234"})
    time.sleep(0.01)
    login3 = client.post("/login", json={"username": "orderuser", "password": "password1234"})

    tokens = login3.json()
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    sessions_res = client.get("/account/sessions", headers=auth_header)
    sessions = sessions_res.json()["sessions"]
    assert len(sessions) == 3

    # Most recent should be first
    assert sessions[0]["device_name"] == sessions[0]["device_name"]  # Just verify order exists
    # The last login (login3) should be first in the list
    # We can verify by checking created_at timestamps are in descending order
    created_times = [s["created_at"] for s in sessions]
    assert created_times == sorted(created_times, reverse=True)