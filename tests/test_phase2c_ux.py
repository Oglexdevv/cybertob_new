"""Phase 2C: a first-run guide and an accessible set of panels.

The guide is deliberately stored on the account, not in the browser, so a
second device does not greet a returning user and no app state leaks into
`localStorage`. These tests also pin the accessibility basics that were
missing: every panel is a dialog, Escape closes the ones that can be
closed, and the admin tabs report which section is showing.
"""

import os
import sqlite3
import tempfile

from backend.core.schema_extensions import apply_schema_extensions


PASSWORD = "a_valid_password_123"
ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def _auth(client, username):
    client.post("/signup", json={"username": username, "password": PASSWORD})
    response = client.post(
        "/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_new_account_is_greeted_once_and_the_choice_persists(client):
    headers = _auth(client, "phase2c_welcome")

    first = client.get("/account/preferences", headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["onboarding_seen"] is False
    assert first.json()["shared_cache_enabled"] is True

    seen = client.put(
        "/account/preferences",
        json={"onboarding_seen": True},
        headers=headers,
    )
    assert seen.status_code == 200, seen.text
    assert seen.json()["onboarding_seen"] is True

    # A later visit (another device, a new browser) must not show it again.
    again = client.get("/account/preferences", headers=headers)
    assert again.json()["onboarding_seen"] is True

    # Changing the other switch must not resurrect the guide.
    toggled = client.put(
        "/account/preferences",
        json={"shared_cache_enabled": False},
        headers=headers,
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json()["onboarding_seen"] is True
    assert toggled.json()["shared_cache_enabled"] is False


def test_preferences_reject_an_empty_update_and_anonymous_callers(client):
    assert client.get("/account/preferences").status_code == 401

    headers = _auth(client, "phase2c_preferences")
    empty = client.put("/account/preferences", json={}, headers=headers)
    assert empty.status_code == 400, empty.text
    assert "No preference" in empty.json()["detail"]


def test_upgraded_database_does_not_greet_existing_accounts():
    """The migration default is the opposite of the fresh-schema default.

    An account that existed before the column has already been using the
    product. Only accounts created with `create_user()` (which writes 0
    explicitly) should see the guide.
    """
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "old.db")
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE users ("
            " username TEXT PRIMARY KEY,"
            " password TEXT,"
            " totp_enabled INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE conversation_threads (id INTEGER PRIMARY KEY)"
        )
        conn.execute("INSERT INTO users (username) VALUES ('old_account')")
        conn.commit()

        apply_schema_extensions(conn)

        row = conn.execute(
            "SELECT onboarding_seen, shared_cache_enabled FROM users "
            "WHERE username = 'old_account'"
        ).fetchone()
        assert row[0] == 1
        assert row[1] == 1
    finally:
        conn.close()
        try:
            os.remove(path)
        except OSError:
            pass


def test_welcome_guide_and_dialog_semantics_are_in_the_real_page():
    html = _read("frontend", "index.html")

    for marker in (
        'id="help-btn"',
        'id="welcome-modal"',
        'id="welcome-title"',
        'id="welcome-start"',
        'id="welcome-close"',
        "/static/style.css?v=20261130ae",
        "/static/app.js?v=20261130ae",
    ):
        assert marker in html, marker

    # Every panel must announce itself as a dialog and take focus.
    assert html.count('class="modal-backdrop') == 6
    assert html.count('aria-modal="true"') == 6
    assert html.count('role="dialog"') == 6
    assert html.count('tabindex="-1"') >= 6

    # Toasts are announced by a screen reader instead of vanishing silently.
    assert 'id="toast" role="status" aria-live="polite"' in html

    # The one-time guide keeps the approved wording: stored on this laptop,
    # never the old absolute "stays on this machine" claim.
    assert "Your data stays yours." in html
    assert "stays on this machine" not in html.lower()

    assert "onclick=" not in html
    assert 'style="' not in html


def test_modal_and_welcome_javascript_follows_the_page_rules():
    js = _read("frontend", "app.js")

    for marker in (
        "let onboardingSeen = null;",
        "function maybeShowWelcome()",
        "function openWelcomeModal()",
        "function closeWelcomeModal()",
        "async function markOnboardingSeen()",
        "function setupModalBehaviour()",
        "const MODAL_CLOSERS",
        "setupModalBehaviour();",
        'method: "PUT"',
        "onboarding_seen",
    ):
        assert marker in js, marker

    # Focus returns to the opener; the backup-code screen is intentionally
    # absent from the closers because Escape must not strand enrollment.
    assert "modalOpeners" in js
    assert "opener.focus()" in js
    assert '"backup-modal":' not in js
    assert '"welcome-modal": closeWelcomeModal' in js

    # No app state in the browser's storage (Tier 3 rule, still enforced).
    assert "localStorage.setItem" not in js

    css = _read("frontend", "style.css")
    assert ".welcome-list" in css
    assert "max-height: 90dvh" in css


def test_admin_tabs_report_the_selected_section():
    html = _read("frontend", "index.html")
    assert html.count('role="tab"') == 6
    assert html.count('aria-selected="true"') == 1
    assert html.count('aria-selected="false"') == 5

    js = _read("frontend", "app.js")
    assert 'button.setAttribute("aria-selected"' in js
    assert "ArrowLeft" in js
    assert "ArrowRight" in js
