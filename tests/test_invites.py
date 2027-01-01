# 🧠 One-time invite-code regression tests (Tier 0)
#
# The beta is invite-only. These tests lock in the properties that make a
# one-time code different from the old shared SIGNUP_INVITE_CODE:
#   - only a keyed HMAC is stored, never the plaintext;
#   - a code works exactly once;
#   - expired and revoked codes do not work;
#   - a rejected signup releases the code instead of burning it;
#   - the signup kill switch and the legacy shared code still work.

from datetime import datetime, timedelta, timezone

import backend.routes.auth as auth_routes
from backend.core.db import get_connection
from backend.core.invites import (
    _hash_code,
    consume_invite,
    create_invite,
    list_invites,
    release_invite,
    revoke_invite,
)

PASSWORD = "a_valid_password_123"


def _signup(client, username, invite_code=""):
    body = {"username": username, "password": PASSWORD}
    if invite_code:
        body["invite_code"] = invite_code
    return client.post("/signup", json=body)


# ── Core invite mechanics ────────────────────────────────────────────────

def test_invite_is_formatted_and_not_stored_in_plaintext():
    code = create_invite(note="unit test invite")

    assert code.startswith("CYB-")
    assert len(code.split("-")) == 4

    conn = get_connection()
    rows = conn.execute("SELECT * FROM invite_codes").fetchall()
    conn.close()

    stored = "\n".join(str(row) for row in rows)
    assert code not in stored
    assert code.replace("-", "") not in stored
    assert _hash_code(code) in stored


def test_invite_can_be_consumed_only_once():
    code = create_invite()

    assert consume_invite(code, "inviteuser1") is True
    assert consume_invite(code, "inviteuser2") is False


def test_unknown_invite_is_rejected():
    assert consume_invite("CYB-AAAA-BBBB-CCCC", "nobody") is False


def test_expired_invite_is_rejected():
    code = create_invite()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    conn = get_connection()
    conn.execute(
        "UPDATE invite_codes SET expires_at = ? WHERE code_hash = ?",
        (past, _hash_code(code)),
    )
    conn.commit()
    conn.close()

    assert consume_invite(code, "inviteuser3") is False


def test_revoked_invite_is_rejected():
    code = create_invite()

    assert revoke_invite(code) is True
    assert consume_invite(code, "inviteuser4") is False


def test_releasing_a_consumed_invite_makes_it_usable_again():
    code = create_invite()

    assert consume_invite(code, "inviteuser5") is True
    release_invite(code, "inviteuser5")
    assert consume_invite(code, "inviteuser6") is True


def test_list_invites_never_exposes_the_plaintext():
    code = create_invite(note="listing test")

    rows = list_invites()
    rendered = repr(rows)

    assert code not in rendered
    assert code.replace("-", "") not in rendered
    assert any(row["note"] == "listing test" for row in rows)


# ── Signup integration ───────────────────────────────────────────────────

def test_signup_requires_an_invite_when_the_policy_is_on(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "REQUIRE_INVITE_CODE", True)
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "")
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", True)

    res = _signup(client, "inviteneeded")

    assert res.status_code == 403, res.text
    # No account was created.
    assert client.post(
        "/login", json={"username": "inviteneeded", "password": PASSWORD}
    ).status_code == 401


def test_one_time_invite_creates_exactly_one_account(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "REQUIRE_INVITE_CODE", True)
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "")
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", True)

    code = create_invite()

    first = _signup(client, "invitefirst", code)
    assert first.status_code == 200, first.text

    second = _signup(client, "invitesecond", code)
    assert second.status_code == 403, second.text

    assert client.post(
        "/login", json={"username": "invitesecond", "password": PASSWORD}
    ).status_code == 401


def test_rejected_signup_releases_the_invite(client, monkeypatch):
    # Create the account first, while signup is open.
    assert _signup(client, "inviteexisting").status_code == 200

    monkeypatch.setattr(auth_routes, "REQUIRE_INVITE_CODE", True)
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "")
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", True)

    code = create_invite()

    duplicate = _signup(client, "inviteexisting", code)
    assert duplicate.status_code == 400, duplicate.text

    # The code was not burned: a different username can still use it.
    retry = _signup(client, "invitereleased", code)
    assert retry.status_code == 200, retry.text


def test_legacy_shared_invite_code_still_works(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "REQUIRE_INVITE_CODE", True)
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "legacy-beta-code")
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", True)

    assert _signup(client, "invitelegacy", "legacy-beta-code").status_code == 200


def test_non_ascii_invite_does_not_crash_the_server(client, monkeypatch):
    """hmac.compare_digest() raises on non-ASCII str; bytes must be used."""
    monkeypatch.setattr(auth_routes, "REQUIRE_INVITE_CODE", True)
    monkeypatch.setattr(auth_routes, "SIGNUP_INVITE_CODE", "legacy-beta-code")
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", True)

    res = _signup(client, "inviteunicode", "\U0001f4a5")

    assert res.status_code == 403, res.text


def test_signup_kill_switch_closes_the_door(client, monkeypatch):
    monkeypatch.setattr(auth_routes, "SIGNUP_ENABLED", False)

    res = _signup(client, "inviteclosed")

    assert res.status_code == 403, res.text
    assert client.post(
        "/login", json={"username": "inviteclosed", "password": PASSWORD}
    ).status_code == 401
