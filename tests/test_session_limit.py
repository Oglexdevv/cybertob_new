"""Every account keeps only the newest N live sessions.

A stolen laptop, or a browser left signed in on an old device, must not stay
signed in forever just because the account accumulated refresh tokens. The
cap is deliberately generous (10 by default) and only bites on a new login,
never on the normal rotation that happens on every page load.
"""

from fastapi.testclient import TestClient

from backend.core import auth as auth_module
from backend.core.db import get_connection

PASSWORD = "a_valid_password_123"


def _signup(client: TestClient, username: str) -> None:
    res = client.post(
        "/signup", json={"username": username, "password": PASSWORD}
    )
    assert res.status_code == 200, res.text


def _login(client: TestClient, username: str) -> str:
    res = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _sessions(client: TestClient, access_token: str) -> list:
    res = client.get(
        "/account/sessions",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert res.status_code == 200, res.text
    return res.json()["sessions"]


def _all_tokens(username: str) -> list:
    conn = get_connection()
    try:
        return conn.execute(
            "SELECT jti, revoked FROM refresh_tokens "
            "WHERE username = ? ORDER BY created_at, rowid",
            (username,),
        ).fetchall()
    finally:
        conn.close()


def test_new_login_beyond_the_cap_revokes_the_oldest(client, monkeypatch):
    monkeypatch.setattr(auth_module, "MAX_ACTIVE_SESSIONS_PER_USER", 3)
    username = "sessioncapuser"
    _signup(client, username)

    tokens = [_login(client, username) for _ in range(5)]

    # The user sees exactly the cap, and they are the newest three.
    sessions = _sessions(client, tokens[-1])
    assert len(sessions) == 3

    rows = _all_tokens(username)
    assert len(rows) == 5
    # Oldest two revoked, newest three live. Order is insertion order.
    assert [row[1] for row in rows] == [1, 1, 0, 0, 0]


def test_cap_zero_means_unlimited(client, monkeypatch):
    monkeypatch.setattr(auth_module, "MAX_ACTIVE_SESSIONS_PER_USER", 0)
    username = "sessionuncapped"
    _signup(client, username)

    tokens = [_login(client, username) for _ in range(4)]

    assert len(_sessions(client, tokens[-1])) == 4
    assert all(row[1] == 0 for row in _all_tokens(username))


def test_rotation_does_not_revoke_another_device(client, monkeypatch):
    """A page-load refresh must not count as a new device.

    Rotation revokes the old token and inserts its replacement, so the
    live session count is unchanged. If the cap were applied naively, the
    oldest *other* device would be logged out every time a page loaded.
    """
    monkeypatch.setattr(auth_module, "MAX_ACTIVE_SESSIONS_PER_USER", 2)
    username = "sessionrotatecap"
    _signup(client, username)

    _login(client, username)
    first_refresh = client.cookies.get("cybertob_refresh")
    assert first_refresh
    second = _login(client, username)
    assert len(_sessions(client, second)) == 2

    # Rotate the first device's token through the normal refresh path.
    res = client.post("/refresh", json={"refresh_token": first_refresh})
    assert res.status_code == 200, res.text

    # Still two live sessions: the second device and the rotated first.
    remaining = _sessions(client, second)
    assert len(remaining) == 2

    rows = _all_tokens(username)
    live = [row for row in rows if row[1] == 0]
    assert len(live) == 2
