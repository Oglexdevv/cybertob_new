"""Slice 4: roles, admin console and the shared knowledge browser."""

from backend.core.invites import consume_invite
from backend.core.users import set_user_role
from backend.core.db import get_connection


PASSWORD = "a_valid_password_123"


def _auth(client, username, admin=False):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post("/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    if admin:
        assert set_user_role(username, "admin") is True
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _insert_knowledge(question, answer, status, confidence):
    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO knowledge_base (
            query_normalized, answer_text, source_urls, created_at,
            hit_count, verification_status, confidence_score
        ) VALUES (?, ?, '[]', datetime('now'), 1, ?, ?)
        """,
        (question, answer, status, confidence),
    )
    conn.commit()
    entry_id = cursor.lastrowid
    conn.close()
    return entry_id


def test_admin_routes_require_an_admin_role(client):
    headers = _auth(client, "slice4_plain_user")
    for path in (
        "/admin/overview",
        "/admin/activity",
        "/admin/users",
        "/admin/invites",
        "/admin/audit",
    ):
        response = client.get(path, headers=headers)
        assert response.status_code == 403, (path, response.text)
    assert client.get("/admin/overview").status_code == 401


def test_profile_reports_role_and_demotion_is_immediate(client):
    admin = _auth(client, "slice4_admin_a", admin=True)
    member = _auth(client, "slice4_member_a")

    profile = client.get("/account/profile", headers=member)
    assert profile.status_code == 200, profile.text
    assert profile.json() == {"username": "slice4_member_a", "role": "user"}

    promoted = client.post(
        "/admin/users/slice4_member_a/role",
        json={"role": "admin"},
        headers=admin,
    )
    assert promoted.status_code == 200, promoted.text
    assert client.get("/account/profile", headers=member).json()["role"] == "admin"
    assert client.get("/admin/overview", headers=member).status_code == 200

    # The old access token must not keep admin powers after a demotion.
    demoted = client.post(
        "/admin/users/slice4_member_a/role",
        json={"role": "user"},
        headers=admin,
    )
    assert demoted.status_code == 200, demoted.text
    assert client.get("/admin/overview", headers=member).status_code == 403


def test_overview_and_user_list_never_expose_secrets(client):
    admin = _auth(client, "slice4_admin_b", admin=True)
    _auth(client, "slice4_member_b")

    overview = client.get("/admin/overview", headers=admin)
    assert overview.status_code == 200, overview.text
    data = overview.json()
    for key in (
        "users",
        "admins",
        "threads",
        "messages",
        "uploads",
        "active_sessions",
        "messages_today",
        "knowledge_verified",
        "knowledge_total",
        "pending_invites",
    ):
        assert key in data
    assert data["admins"] >= 1

    users = client.get("/admin/users", headers=admin)
    assert users.status_code == 200, users.text
    rows = users.json()["users"]
    assert any(row["username"] == "slice4_member_b" for row in rows)
    forbidden = {"password", "totp_secret", "backup_codes"}
    for row in rows:
        assert not forbidden.intersection(row)
        assert {"username", "role", "two_factor_enabled", "messages_today"} <= set(row)


def test_admin_can_create_list_and_revoke_an_invite(client):
    admin = _auth(client, "slice4_admin_c", admin=True)
    created = client.post(
        "/admin/invites",
        json={"note": "beta - console test"},
        headers=admin,
    )
    assert created.status_code == 200, created.text
    code = created.json()["code"]
    assert code.startswith("CYB-")

    listed = client.get("/admin/invites", headers=admin)
    assert listed.status_code == 200, listed.text
    invites = listed.json()["invites"]
    target = next(item for item in invites if item["note"] == "beta - console test")
    assert target["revoked"] is False
    assert target["used_at"] is None
    assert len(target["id"]) == 8

    revoked = client.delete(f"/admin/invites/{target['id']}", headers=admin)
    assert revoked.status_code == 200, revoked.text
    assert consume_invite(code, "slice4_revoked_invitee") is False


def test_shared_knowledge_shows_only_verified_answers(client):
    user = _auth(client, "slice4_knowledge_user")
    admin = _auth(client, "slice4_admin_d", admin=True)

    verified_id = _insert_knowledge(
        "slice4 verified question",
        "A verified answer.",
        "verified",
        0.95,
    )
    _insert_knowledge(
        "slice4 unverified question",
        "An unverified answer.",
        "unverified",
        0.1,
    )
    _insert_knowledge(
        "slice4 low confidence question",
        "A low confidence answer.",
        "verified",
        0.2,
    )

    public = client.get("/knowledge/search?q=slice4", headers=user)
    assert public.status_code == 200, public.text
    questions = [entry["question"] for entry in public.json()["entries"]]
    assert questions == ["slice4 verified question"]
    assert public.headers["Cache-Control"] == "no-store"

    admin_view = client.get("/admin/knowledge?q=slice4", headers=admin)
    assert admin_view.status_code == 200, admin_view.text
    assert len(admin_view.json()["entries"]) == 3

    removed = client.delete(f"/admin/knowledge/{verified_id}", headers=admin)
    assert removed.status_code == 200, removed.text
    public_after = client.get("/knowledge/search?q=slice4", headers=user)
    assert public_after.json()["entries"] == []

    forbidden = client.delete(f"/admin/knowledge/{verified_id}", headers=user)
    assert forbidden.status_code == 403


def test_admin_session_revocation_and_audit_view(client):
    admin = _auth(client, "slice4_admin_e", admin=True)
    member = _auth(client, "slice4_member_e")

    revoked = client.delete("/admin/users/slice4_member_e/sessions", headers=admin)
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] is True

    audit = client.get("/admin/audit?limit=20", headers=admin)
    assert audit.status_code == 200, audit.text
    events = audit.json()["events"]
    assert any(event["event_type"] == "admin.action" for event in events)
    assert audit.headers["Cache-Control"] == "no-store"


def test_unknown_accounts_and_bad_roles_are_rejected(client):
    admin = _auth(client, "slice4_admin_f", admin=True)
    missing = client.post(
        "/admin/users/slice4_no_such_user/role",
        json={"role": "admin"},
        headers=admin,
    )
    assert missing.status_code == 404

    invalid = client.post(
        "/admin/users/slice4_admin_f/role",
        json={"role": "owner"},
        headers=admin,
    )
    assert invalid.status_code == 422
