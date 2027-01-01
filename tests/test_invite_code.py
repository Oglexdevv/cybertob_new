# 🧠 Tests for the signup invite-code gate. conftest.py doesn't set
# SIGNUP_INVITE_CODE, so config.py's default (blank/open) applies unless
# a test explicitly overrides it — these tests patch the config value
# directly to simulate both states.

from backend.routes import auth as auth_routes


def test_signup_open_when_no_invite_code_configured(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "")
    res = client.post(
        "/signup",
        json={"username": "openuser1", "password": "a_valid_password_123"},
    )
    assert res.status_code == 200


def test_signup_blocked_without_correct_code_when_configured(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "letmein2026")
    res = client.post(
        "/signup",
        json={"username": "blockeduser1", "password": "a_valid_password_123"},
    )
    assert res.status_code == 403

def test_signup_blocked_with_wrong_code(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "letmein2026")
    res = client.post(
        "/signup",
        json={
            "username": "blockeduser2",
            "password": "a_valid_password_123",
            "invite_code": "wrongcode",
        },
    )
    assert res.status_code == 403

def test_signup_succeeds_with_correct_code(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "letmein2026")
    res = client.post(
        "/signup",
        json={
            "username": "alloweduser1",
            "password": "a_valid_password_123",
            "invite_code": "letmein2026",
        },
    )
    assert res.status_code == 200