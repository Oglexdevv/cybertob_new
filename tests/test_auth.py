# 🧠 Tests for signup, login, and account security.
# These exist so a future code change can't silently break auth again —
# like the bcrypt/passlib version conflict did before it was caught.

def test_signup_rejects_short_password(client):
    res = client.post("/signup", json={"username": "testuser1", "password": "short"})
    assert res.status_code == 400

def test_signup_rejects_bad_username(client):
    res = client.post("/signup", json={"username": "a!b", "password": "a_valid_password_123"})
    assert res.status_code == 400

def test_signup_succeeds_with_valid_credentials(client):
    res = client.post("/signup", json={"username": "testuser2", "password": "a_valid_password_123"})
    assert res.status_code == 200

def test_signup_rejects_duplicate_username(client):
    client.post("/signup", json={"username": "testuser3", "password": "a_valid_password_123"})
    res = client.post("/signup", json={"username": "testuser3", "password": "a_different_password_456"})
    assert res.status_code == 400

def test_login_sets_refresh_cookie_and_returns_access_token(client):
    client.post("/signup", json={"username": "testuser4", "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": "testuser4", "password": "a_valid_password_123"})
    assert res.status_code == 200
    data = res.json()
    assert "access_token" in data
    assert data["username"] == "testuser4"
    # Tier 3: the refresh token is an HttpOnly cookie, never a JSON field.
    assert "refresh_token" not in data
    assert client.cookies.get("cybertob_refresh")

def test_login_rejects_wrong_password(client):
    client.post("/signup", json={"username": "testuser5", "password": "a_valid_password_123"})
    res = client.post("/login", json={"username": "testuser5", "password": "wrong_password_here"})
    assert res.status_code == 401

def test_account_locks_after_repeated_failures(client):
    client.post("/signup", json={"username": "testuser6", "password": "a_valid_password_123"})
    for _ in range(8):
        client.post("/login", json={"username": "testuser6", "password": "wrong_password_here"})
    # The 8th failure should trigger the lock (LOGIN_LOCKOUT_THRESHOLD default = 8)
    res = client.post("/login", json={"username": "testuser6", "password": "a_valid_password_123"})
    assert res.status_code == 423

def test_refresh_token_issues_new_access_token(client):
    client.post("/signup", json={"username": "testuser7", "password": "a_valid_password_123"})
    client.post("/login", json={"username": "testuser7", "password": "a_valid_password_123"})
    refresh_token = client.cookies.get("cybertob_refresh")
    res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert res.status_code == 200
    assert "access_token" in res.json()

def test_access_token_rejected_by_refresh_endpoint(client):
    client.post("/signup", json={"username": "testuser8", "password": "a_valid_password_123"})
    login_res = client.post("/login", json={"username": "testuser8", "password": "a_valid_password_123"})
    access_token = login_res.json()["access_token"]
    # An access token should NOT work where a refresh token is expected.
    # (A valid refresh cookie is also present; the body token wins and is
    # still rejected.)
    res = client.post("/refresh", json={"refresh_token": access_token})
    assert res.status_code == 401
