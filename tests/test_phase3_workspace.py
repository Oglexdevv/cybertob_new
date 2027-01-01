"""Phase 3 — workspace organisation: pin, archive, clear all."""

PASSWORD = "a_valid_password_123"


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post("/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _new_thread(client, headers, title="Chat"):
    res = client.post("/chat/conversations", json={"title": title}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["conversation"]


def test_pin_and_archive_thread(client):
    headers = _auth(client, "ws_pin_user")
    thread = _new_thread(client, headers, "Pin me")

    res = client.post(
        f"/chat/conversations/{thread['id']}/pin", params={"pinned": "true"}, headers=headers
    )
    assert res.status_code == 200, res.text
    assert res.json()["conversation"]["pinned"] is True

    # Pinned threads sort first.
    second = _new_thread(client, headers, "Second")
    listed = client.get("/chat/conversations", headers=headers).json()["conversations"]
    assert listed[0]["id"] == thread["id"]

    # Archive hides from the default list.
    res = client.post(
        f"/chat/conversations/{thread['id']}/archive", params={"archived": "true"}, headers=headers
    )
    assert res.status_code == 200, res.text
    assert res.json()["conversation"]["archived"] is True

    default_list = client.get("/chat/conversations", headers=headers).json()["conversations"]
    assert all(t["id"] != thread["id"] for t in default_list)

    with_archived = client.get(
        "/chat/conversations", params={"include_archived": "true"}, headers=headers
    ).json()["conversations"]
    assert any(t["id"] == thread["id"] for t in with_archived)

    # Unarchive restores.
    client.post(
        f"/chat/conversations/{thread['id']}/archive", params={"archived": "false"}, headers=headers
    )
    default_list = client.get("/chat/conversations", headers=headers).json()["conversations"]
    assert any(t["id"] == thread["id"] for t in default_list)


def test_clear_all_chats(client):
    headers = _auth(client, "ws_clear_user")
    _new_thread(client, headers, "A")
    _new_thread(client, headers, "B")

    res = client.delete("/chat/conversations", headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["removed"] == 2

    listed = client.get("/chat/conversations", headers=headers).json()["conversations"]
    assert listed == []


def test_clear_all_requires_no_active_requests(client):
    headers = _auth(client, "ws_clear_empty")
    res = client.delete("/chat/conversations", headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["removed"] == 0


def test_frontend_workspace_controls_present():
    html = open("frontend/index.html", encoding="utf-8").read()
    assert 'id="toggle-archived-btn"' in html
    assert 'id="clear-all-chats-btn"' in html
    js = open("frontend/app.js", encoding="utf-8").read()
    assert "pinThread" in js
    assert "archiveThread" in js
    assert "clearAllChats" in js
    assert "toggleArchived" in js
    css = open("frontend/style.css", encoding="utf-8").read()
    assert ".thread-item.archived" in css
    assert ".thread-item.pinned" in css


def test_delete_thread_handler_has_a_definition():
    """The X button called a function that Slice 3 had accidentally removed.

    Clicking it threw `ReferenceError: deleteThread is not defined`, so the
    chat was never deleted. A bare "deleteThread" substring check passed
    because the call site was still there; assert the definition too.
    """
    js = open("frontend/app.js", encoding="utf-8").read()
    assert "async function deleteThread(conversationId) {" in js
    assert "deleteBtn.addEventListener(\"click\", () => deleteThread(thread.id))" in js
    # Correct verb and path: removing a chat must hit the DELETE route.
    assert 'apiFetch("/chat/conversations/" + conversationId, {' in js
    assert 'method: "DELETE"' in js
