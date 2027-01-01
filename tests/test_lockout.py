# 🧠 Scoped account lockout (Tier 0)
#
# The old rule locked a username after 8 failures from anywhere. That let
# anyone who knew the owner's username lock the owner out with eight
# wrong passwords. Failures are now counted per (username, IP), with a
# much higher account-wide ceiling for a distributed attack.

import backend.core.lockout as lockout


def test_failures_lock_only_the_source_ip():
    username = "lockvictim1"

    for _ in range(8):
        lockout.record_failed_attempt(username, "203.0.113.5")

    assert lockout.is_locked_out(username, "203.0.113.5") is True
    # A different source (the real owner) is unaffected.
    assert lockout.is_locked_out(username, "198.51.100.9") is False


def test_successful_login_clears_the_source_and_global_counters():
    username = "lockvictim2"
    ip = "203.0.113.7"

    for _ in range(3):
        lockout.record_failed_attempt(username, ip)
    assert lockout.is_locked_out(username, ip) is False

    lockout.reset_attempts(username, ip)

    assert lockout.is_locked_out(username, ip) is False
    # The counters are gone, so a new failure starts again at one.
    count, locked = lockout.record_failed_attempt(username, ip)
    assert count == 1
    assert locked is False


def test_account_wide_threshold_catches_a_distributed_attack(monkeypatch):
    username = "lockvictim3"
    monkeypatch.setattr(lockout, "LOGIN_LOCKOUT_ACCOUNT_THRESHOLD", 3)

    for ip in ("192.0.2.1", "192.0.2.2", "192.0.2.3"):
        lockout.record_failed_attempt(username, ip)

    # The global row is locked, so every source is now refused.
    assert lockout.is_locked_out(username, "192.0.2.1") is True
    assert lockout.is_locked_out(username, "192.0.2.99") is True


def test_a_locked_pair_returns_423_from_the_login_route(client):
    username = "lockroute"
    password = "a_valid_password_123"
    assert client.post(
        "/signup", json={"username": username, "password": password}
    ).status_code == 200

    for _ in range(8):
        client.post(
            "/login", json={"username": username, "password": "wrong_password_here"}
        )

    res = client.post("/login", json={"username": username, "password": password})
    assert res.status_code == 423, res.text
