# Test for "do you know what" false positive
import pytest


def _signup_and_login(client, username="chatuser"):
    client.post("/signup", json={"username": username, "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": username, "password": "a_valid_password_123"})
    return res.json()["access_token"]


def test_do_you_know_what_not_false_positive(client):
    """The phrase 'do you know what' should NOT trigger a false positive (e.g., time response)."""
    token = _signup_and_login(client, "test_user_know")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "do you know what"}, headers=headers)
    print("Status:", res.status_code)
    print("Response:", res.json())
    assert res.status_code == 200
    response = res.json()["response"].lower()
    # Should NOT be the canned time response
    assert "current time is" not in response
    # Should be a normal conversational response
    assert len(response) > 10


def test_do_you_know_what_time_is_it(client):
    """The phrase 'do you know what time it is' SHOULD trigger time response."""
    token = _signup_and_login(client, "test_user_know2")
    headers = {"Authorization": f"Bearer {token}"}
    res = client.post("/chat", json={"message": "do you know what time it is"}, headers=headers)
    print("Status:", res.status_code)
    print("Response:", res.json())
    assert res.status_code == 200
    response = res.json()["response"].lower()
    # SHOULD be the canned time response
    assert "current time is" in response