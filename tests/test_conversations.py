"""Slice 2: conversation threads, memory viewer and safe regeneration."""

import asyncio

from backend.core.db import get_connection, init_db
from backend.core.request_queue import get_queue


PASSWORD = "a_valid_password_123"


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _new_thread(client, headers, title=None):
    response = client.post(
        "/chat/conversations", json={"title": title}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def _messages(client, headers, conversation_id):
    response = client.get(
        f"/chat/conversations/{conversation_id}/messages", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def test_old_flat_history_is_backfilled_once(client):
    username = "slice2_legacy_migration"
    conn = get_connection()
    conn.execute(
        "INSERT INTO conversations (username, role, message) VALUES (?, 'user', ?)",
        (username, "old message"),
    )
    conn.commit()
    conn.close()

    init_db()
    init_db()  # A restart must not create another legacy thread.

    conn = get_connection()
    threads = conn.execute(
        "SELECT id, is_legacy FROM conversation_threads WHERE username = ?",
        (username,),
    ).fetchall()
    scoped = conn.execute(
        "SELECT conversation_id FROM conversations WHERE username = ?",
        (username,),
    ).fetchall()
    conn.close()

    assert len(threads) == 1
    assert threads[0][1] == 1
    assert scoped == [(threads[0][0],)]


def test_thread_crud_search_scoping_and_no_store(client):
    owner = _auth(client, "slice2_owner")
    stranger = _auth(client, "slice2_stranger")

    first = _new_thread(client, owner)
    second = _new_thread(client, owner, "Second project")

    response = client.post(
        f"/chat/conversations/{first['id']}/rename",
        json={"title": "Contract review"},
        headers=owner,
    )
    assert response.status_code == 200, response.text
    assert response.json()["conversation"]["title"] == "Contract review"
    assert response.headers["Cache-Control"] == "no-store"

    for thread_id, expression in ((first["id"], "calc 1+1"), (second["id"], "calc 2+2")):
        response = client.post(
            "/chat",
            json={"message": expression, "conversation_id": thread_id},
            headers=owner,
        )
        assert response.status_code == 200, response.text
        assert response.json()["conversation_id"] == thread_id

    first_messages = _messages(client, owner, first["id"])
    second_messages = _messages(client, owner, second["id"])
    assert [item["content"] for item in first_messages] == ["calc 1+1", "1+1 = 2"]
    assert [item["content"] for item in second_messages] == ["calc 2+2", "2+2 = 4"]

    response = client.get("/chat/conversations?q=1%2B1", headers=owner)
    assert response.status_code == 200
    found = response.json()["conversations"]
    assert [item["id"] for item in found] == [first["id"]]
    assert found[0]["message_count"] == 2

    # IDs are not authorization: another account cannot read/rename/delete.
    assert client.get(
        f"/chat/conversations/{first['id']}/messages", headers=stranger
    ).status_code == 404
    assert client.post(
        f"/chat/conversations/{first['id']}/rename",
        json={"title": "stolen"},
        headers=stranger,
    ).status_code == 404
    assert client.delete(
        f"/chat/conversations/{first['id']}", headers=stranger
    ).status_code == 404
    assert client.post(
        "/chat",
        json={"message": "hello", "conversation_id": first["id"]},
        headers=stranger,
    ).status_code == 404


def test_memory_viewer_is_lossless_owner_scoped_and_deletable(client):
    owner = _auth(client, "slice2_memory_owner")
    stranger = _auth(client, "slice2_memory_stranger")

    response = client.post(
        "/chat", json={"message": "my name is SliceTwo"}, headers=owner
    )
    assert response.status_code == 200, response.text

    response = client.get("/account/memory", headers=owner)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    items = [item for item in response.json()["memory"] if item["key"] == "name"]
    assert len(items) == 1  # Brain + offline tool extraction is deduplicated.
    assert items[0]["value"] == "SliceTwo"

    memory_id = items[0]["id"]
    assert client.delete(
        f"/account/memory/{memory_id}", headers=stranger
    ).status_code == 404
    assert client.delete(
        f"/account/memory/{memory_id}", headers=owner
    ).status_code == 200
    remaining = client.get("/account/memory", headers=owner).json()["memory"]
    assert all(item["id"] != memory_id for item in remaining)


def test_regenerate_replaces_latest_answer_without_duplicate_history(client):
    headers = _auth(client, "slice2_regenerate")
    thread = _new_thread(client, headers)
    original_text = "calc (2+3)*4"

    response = client.post(
        "/chat",
        json={"message": original_text, "conversation_id": thread["id"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    before = _messages(client, headers, thread["id"])
    assert len(before) == 2
    user_id = before[0]["id"]
    assistant_id = before[1]["id"]

    response = client.post(
        "/chat",
        json={
            "message": original_text,
            "conversation_id": thread["id"],
            "regenerate_from_message_id": user_id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text

    after = _messages(client, headers, thread["id"])
    assert len(after) == 2
    assert [item["id"] for item in after] == [user_id, assistant_id]
    assert after[0]["content"] == original_text
    assert after[1]["content"] == "(2+3)*4 = 20"

    # Only the latest completed exchange is eligible.
    response = client.post(
        "/chat",
        json={"message": "calc 8/2", "conversation_id": thread["id"]},
        headers=headers,
    )
    assert response.status_code == 200
    stale = client.post(
        "/chat",
        json={
            "message": original_text,
            "conversation_id": thread["id"],
            "regenerate_from_message_id": user_id,
        },
        headers=headers,
    )
    assert stale.status_code == 409


def test_streaming_regenerate_does_not_relearn_memory(client):
    headers = _auth(client, "slice2_regen_streaming")
    thread = _new_thread(client, headers)
    text = "my name is Regrow"

    response = client.post(
        "/chat/stream",
        json={"message": text, "conversation_id": thread["id"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    before = _messages(client, headers, thread["id"])
    memory_before = client.get("/account/memory", headers=headers).json()["memory"]

    response = client.post(
        "/chat/stream",
        json={
            "message": text,
            "conversation_id": thread["id"],
            "regenerate_from_message_id": before[0]["id"],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    after = _messages(client, headers, thread["id"])
    memory_after = client.get("/account/memory", headers=headers).json()["memory"]

    assert len(after) == 2
    assert [item["id"] for item in after] == [item["id"] for item in before]
    assert memory_after == memory_before


def test_regenerate_rejects_changed_text_and_cross_user_message(client):
    owner = _auth(client, "slice2_regen_owner")
    stranger = _auth(client, "slice2_regen_other")
    thread = _new_thread(client, owner)
    text = "calc 10-3"
    client.post(
        "/chat",
        json={"message": text, "conversation_id": thread["id"]},
        headers=owner,
    )
    user_id = _messages(client, owner, thread["id"])[0]["id"]

    changed = client.post(
        "/chat",
        json={
            "message": "calc 10-4",
            "conversation_id": thread["id"],
            "regenerate_from_message_id": user_id,
        },
        headers=owner,
    )
    assert changed.status_code == 409

    cross_user = client.post(
        "/chat",
        json={
            "message": text,
            "conversation_id": thread["id"],
            "regenerate_from_message_id": user_id,
        },
        headers=stranger,
    )
    assert cross_user.status_code == 404


def test_delete_thread_removes_sql_and_calls_vector_cleanup(client, monkeypatch):
    headers = _auth(client, "slice2_delete")
    thread = _new_thread(client, headers)
    client.post(
        "/chat",
        json={"message": "calc 6*7", "conversation_id": thread["id"]},
        headers=headers,
    )
    message_ids = [item["id"] for item in _messages(client, headers, thread["id"])]
    calls = []

    def fake_delete(user_id, conversation_id, ids):
        calls.append((user_id, conversation_id, ids))
        return True

    monkeypatch.setattr(
        "backend.core.vector_memory.delete_conversation_sync", fake_delete
    )
    response = client.delete(
        f"/chat/conversations/{thread['id']}", headers=headers
    )
    assert response.status_code == 200, response.text
    assert calls == [("slice2_delete", thread["id"], message_ids)]
    assert client.get(
        f"/chat/conversations/{thread['id']}/messages", headers=headers
    ).status_code == 404
    assert client.post(
        "/chat",
        json={"message": "hello", "conversation_id": thread["id"]},
        headers=headers,
    ).status_code == 404


def test_delete_thread_refuses_active_queue_job(client, monkeypatch):
    headers = _auth(client, "slice2_delete_active")
    thread = _new_thread(client, headers)
    queue = get_queue()
    monkeypatch.setattr(
        queue,
        "get_user_status",
        lambda user_id: [{
            "conversation_id": thread["id"],
            "status": "processing",
        }],
    )
    response = client.delete(
        f"/chat/conversations/{thread['id']}", headers=headers
    )
    assert response.status_code == 409
    monkeypatch.undo()
    assert client.get(
        f"/chat/conversations/{thread['id']}/messages", headers=headers
    ).status_code == 200


def test_vector_cleanup_matches_legacy_message_ids_and_thread_metadata(monkeypatch):
    from backend.core import vector_memory

    class FakeCollection:
        def count(self):
            return 3

        def get(self, include, limit):
            return {
                "ids": ["a", "b", "c"],
                "metadatas": [
                    {"message_id": 11},
                    {"message_id": 12, "conversation_id": 7},
                    {"message_id": 13, "conversation_id": 8},
                ],
            }

        def delete(self, ids):
            self.deleted = ids

    fake = FakeCollection()
    monkeypatch.setattr(vector_memory, "_get_user_collection", lambda user_id: fake)
    # Call the coroutine directly; the sync executor is intentionally not used.
    coroutine = vector_memory.delete_messages("slice2_vector", [11], conversation_id=7)
    # _run_async is not involved here, so a plain event loop is sufficient.
    assert asyncio.run(coroutine) is True
    assert fake.deleted == ["a", "b"]


def test_export_contains_lossless_threads_and_memory_items(client):
    headers = _auth(client, "slice2_export")
    thread = _new_thread(client, headers, "Exported thread")
    client.post(
        "/chat",
        json={"message": "my name is Exported", "conversation_id": thread["id"]},
        headers=headers,
    )

    response = client.get("/account/export", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    exported = [item for item in data["conversation_threads"] if item["id"] == thread["id"]]
    assert len(exported) == 1
    assert exported[0]["title"] == "Exported thread"
    assert [item["role"] for item in exported[0]["messages"]] == ["user", "assistant"]
    assert any(
        item["key"] == "name" and item["value"] == "Exported"
        for item in data["memory_items"]
    )
    # Existing consumers keep their original flat structures.
    assert isinstance(data["conversation_history"], list)
    assert isinstance(data["memory"], dict)


def test_account_deletion_removes_thread_rows(client):
    headers = _auth(client, "slice2_account_delete")
    thread = _new_thread(client, headers)
    client.post(
        "/chat",
        json={"message": "hello", "conversation_id": thread["id"]},
        headers=headers,
    )
    response = client.request(
        "DELETE",
        "/account/delete",
        headers={**headers, "X-2FA-Code": "unused"},
        json={"password": PASSWORD},
    )
    # This account has no TOTP, so password confirmation is sufficient.
    assert response.status_code == 200, response.text

    conn = get_connection()
    rows = conn.execute(
        "SELECT COUNT(*) FROM conversation_threads WHERE username = ?",
        ("slice2_account_delete",),
    ).fetchone()[0]
    conn.close()
    assert rows == 0


def test_stream_reports_message_ids_for_regeneration(client):
    headers = _auth(client, "slice2_stream_done")
    thread = _new_thread(client, headers)

    response = client.post(
        "/chat/stream",
        json={"message": "calc 3+4", "conversation_id": thread["id"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert '"type": "done"' in response.text

    messages = _messages(client, headers, thread["id"])
    assert len(messages) == 2
    assert f'"user_message_id": {messages[0]["id"]}' in response.text
    assert f'"assistant_message_id": {messages[1]["id"]}' in response.text
    assert f'"conversation_id": {thread["id"]}' in response.text
