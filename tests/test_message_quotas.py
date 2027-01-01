"""Daily message quota regression tests.

One RTX 4050 serves every beta user through one queue. The quota exists
so one account cannot consume the machine all day, and so the instance
has a hard ceiling during the private beta.
"""

from datetime import datetime, timedelta, timezone

import backend.core.quotas as quotas
from backend.core.db import get_connection


def _signup_and_login(client, username):
    client.post("/signup", json={"username": username, "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": username, "password": "a_valid_password_123"})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_user_limit_blocks_the_next_message(monkeypatch):
    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 2)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 0)

    first, first_usage = quotas.reserve_message("quotauser1")
    assert first is True
    assert first_usage["used"] == 1
    assert first_usage["remaining"] == 1

    second, second_usage = quotas.reserve_message("quotauser1")
    assert second is True
    assert second_usage["used"] == 2

    third, third_usage = quotas.reserve_message("quotauser1")
    assert third is False
    assert third_usage["blocked_by"] == "user"
    assert third_usage["remaining"] == 0

    # A blocked request must not have incremented the counter.
    assert quotas.get_message_usage("quotauser1")["used"] == 2


def test_release_refunds_a_reserved_slot(monkeypatch):
    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 1)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 0)

    allowed, _ = quotas.reserve_message("quotauser2")
    assert allowed is True
    assert quotas.reserve_message("quotauser2")[0] is False

    quotas.release_message("quotauser2")
    allowed_again, usage = quotas.reserve_message("quotauser2")
    assert allowed_again is True
    assert usage["used"] == 1


def test_global_limit_blocks_everyone(monkeypatch):
    # The instance-wide sum counts every account, and this test session
    # shares one database. Clear today's rows so earlier tests cannot
    # push the global total over this test's small limit.
    conn = get_connection()
    conn.execute("DELETE FROM message_usage")
    conn.commit()
    conn.close()

    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 0)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 2)

    assert quotas.reserve_message("quotauser3")[0] is True
    assert quotas.reserve_message("quotauser4")[0] is True

    allowed, usage = quotas.reserve_message("quotauser5")
    assert allowed is False
    assert usage["blocked_by"] == "global"


def test_yesterdays_rows_do_not_count_toward_today(monkeypatch):
    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 1)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 0)

    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO message_usage (usage_date, username, count) VALUES (?, ?, ?)",
        (yesterday, "quotauser6", 99),
    )
    conn.commit()
    conn.close()

    allowed, usage = quotas.reserve_message("quotauser6")
    assert allowed is True
    assert usage["used"] == 1


def test_chat_route_returns_429_with_retry_after(client, monkeypatch):
    token = _signup_and_login(client, "quotachat")
    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 1)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 0)

    headers = {"Authorization": f"Bearer {token}"}
    first = client.post("/chat", json={"message": "hello"}, headers=headers)
    assert first.status_code == 200, first.text

    second = client.post("/chat", json={"message": "hello again"}, headers=headers)
    assert second.status_code == 429, second.text
    assert "used all 1 messages" in second.json()["detail"]
    assert second.headers.get("Retry-After")


def test_usage_endpoint_reports_the_quota(client, monkeypatch):
    token = _signup_and_login(client, "quotausage")
    monkeypatch.setattr(quotas, "USER_DAILY_MESSAGE_LIMIT", 5)
    monkeypatch.setattr(quotas, "GLOBAL_DAILY_MESSAGE_LIMIT", 0)

    headers = {"Authorization": f"Bearer {token}"}
    client.post("/chat", json={"message": "hello"}, headers=headers)

    res = client.get("/account/usage", headers=headers)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["limit"] == 5
    assert data["used"] >= 1
    assert data["remaining"] == 5 - data["used"]


def test_chat_history_endpoint_is_scoped_to_the_user(client):
    owner = _signup_and_login(client, "quotahistory1")
    other = _signup_and_login(client, "quotahistory2")

    client.post(
        "/chat",
        json={"message": "my name is HistoryOwner"},
        headers={"Authorization": f"Bearer {owner}"},
    )

    mine = client.get("/chat/history", headers={"Authorization": f"Bearer {owner}"})
    assert mine.status_code == 200
    assert any("HistoryOwner" in item["content"] for item in mine.json()["history"])

    theirs = client.get("/chat/history", headers={"Authorization": f"Bearer {other}"})
    assert theirs.status_code == 200
    assert theirs.json()["history"] == []
