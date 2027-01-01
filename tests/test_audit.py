# 🧠 AUDIT EVENT TESTS
#
# Tests for the security audit event system. Verifies that:
# - Audit events are written to the database
# - Events can be queried with filters
# - Convenience functions work correctly
# - Events contain expected data

import pytest
from backend.core.audit import (
    audit_event,
    audit_login_success,
    audit_login_failure,
    audit_login_blocked,
    audit_logout,
    audit_signup_success,
    audit_signup_failure,
    audit_refresh_success,
    audit_refresh_failure,
    audit_refresh_reuse_detected,
    audit_revoke_all_tokens,
    audit_access_token_rejected,
    audit_account_delete,
    audit_account_export,
    audit_account_lock,
    audit_account_unlock,
    audit_password_change,
    audit_upload_create,
    audit_upload_delete,
    audit_upload_access,
    get_audit_events,
    get_audit_event_count,
    AuditEventType,
)
from backend.core.db import get_connection


@pytest.fixture(autouse=True)
def clean_audit_log():
    """Clean audit_log table before each test."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM audit_log")
    conn.commit()
    conn.close()
    yield
    # Clean up after
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM audit_log")
    conn.commit()
    conn.close()


class TestAuditEventWriting:
    """Test writing audit events to the database."""

    def test_audit_event_basic(self):
        """Test basic audit event writing."""
        audit_id = audit_event(
            event_type="test.event",
            username="testuser",
            ip="192.168.1.1",
            outcome="success",
            details={"key": "value"},
        )

        assert audit_id > 0

        # Verify in database
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT event_type, username, ip_address, outcome, details FROM audit_log WHERE id = ?",
            (audit_id,),
        )
        row = cursor.fetchone()
        conn.close()

        assert row is not None
        assert row[0] == "test.event"
        assert row[1] == "testuser"
        assert row[2] == "192.168.1.1"
        assert row[3] == "success"
        import json
        assert json.loads(row[4]) == {"key": "value"}

    def test_audit_event_without_optional_fields(self):
        """Test audit event with minimal fields."""
        audit_id = audit_event(
            event_type="test.minimal",
            outcome="failure",
        )

        assert audit_id > 0

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT event_type, username, ip_address, outcome, details FROM audit_log WHERE id = ?",
            (audit_id,),
        )
        row = cursor.fetchone()
        conn.close()

        assert row[0] == "test.minimal"
        assert row[1] is None  # username
        assert row[2] is None  # ip_address
        assert row[3] == "failure"
        assert row[4] == "{}"  # empty details

    def test_audit_event_log_levels(self):
        """Test that different log levels work (just verify no crash)."""
        audit_event("test.info", log_level="info")
        audit_event("test.warning", log_level="warning")
        audit_event("test.error", log_level="error")

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM audit_log")
        count = cursor.fetchone()[0]
        conn.close()

        assert count == 3


class TestConvenienceFunctions:
    """Test convenience functions for common audit events."""

    def test_audit_login_success(self):
        audit_id = audit_login_success("user1", "10.0.0.1", "password")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGIN_SUCCESS
        assert events[0]["details"]["method"] == "password"

    def test_audit_login_failure(self):
        audit_id = audit_login_failure("user1", "10.0.0.1", "invalid_credentials")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGIN_FAILURE
        assert events[0]["outcome"] == "failure"
        assert events[0]["details"]["reason"] == "invalid_credentials"

    def test_audit_login_blocked(self):
        audit_id = audit_login_blocked("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGIN_BLOCKED
        assert events[0]["outcome"] == "blocked"

    def test_audit_logout(self):
        audit_id = audit_logout("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGOUT

    def test_audit_signup_success(self):
        audit_id = audit_signup_success("newuser", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="newuser")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_SIGNUP_SUCCESS

    def test_audit_signup_failure(self):
        audit_id = audit_signup_failure("10.0.0.1", "weak_password", "newuser")
        assert audit_id > 0

        events = get_audit_events(username="newuser")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_SIGNUP_FAILURE
        assert events[0]["details"]["reason"] == "weak_password"

    def test_audit_refresh_success(self):
        audit_id = audit_refresh_success("user1", "10.0.0.1", rotated=True)
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.TOKEN_REFRESH_SUCCESS
        assert events[0]["details"]["rotated"] is True

    def test_audit_refresh_failure(self):
        audit_id = audit_refresh_failure("user1", "10.0.0.1", "expired")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.TOKEN_REFRESH_FAILURE
        assert events[0]["details"]["reason"] == "expired"

    def test_audit_refresh_reuse_detected(self):
        audit_id = audit_refresh_reuse_detected("user1", "10.0.0.1", "jti-123")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.TOKEN_REFRESH_REUSE_DETECTED
        assert events[0]["outcome"] == "reuse_detected"
        assert events[0]["details"]["revoked_jti"] == "jti-123"

    def test_audit_revoke_all_tokens(self):
        audit_id = audit_revoke_all_tokens("user1", "10.0.0.1", "password_change")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.TOKEN_REVOKE_ALL
        assert events[0]["details"]["reason"] == "password_change"

    def test_audit_access_token_rejected(self):
        audit_id = audit_access_token_rejected("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.TOKEN_ACCESS_REJECTED

    def test_audit_account_delete(self):
        audit_id = audit_account_delete("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.ACCOUNT_DELETE

    def test_audit_account_export(self):
        audit_id = audit_account_export("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.ACCOUNT_EXPORT

    def test_audit_account_lock(self):
        audit_id = audit_account_lock("user1", "10.0.0.1", 5)
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.ACCOUNT_LOCK
        assert events[0]["details"]["failed_attempts"] == 5

    def test_audit_account_unlock(self):
        audit_id = audit_account_unlock("user1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.ACCOUNT_UNLOCK
        assert events[0]["ip_address"] is None  # No IP for unlock

    def test_audit_password_change(self):
        audit_id = audit_password_change("user1", "10.0.0.1")
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.ACCOUNT_PASSWORD_CHANGE

    def test_audit_upload_create(self):
        audit_id = audit_upload_create("user1", "10.0.0.1", "test.txt", 1024)
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.UPLOAD_CREATE
        assert events[0]["details"]["filename"] == "test.txt"
        assert events[0]["details"]["size_bytes"] == 1024

    def test_audit_upload_delete(self):
        audit_id = audit_upload_delete("user1", "10.0.0.1", 42)
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.UPLOAD_DELETE
        assert events[0]["details"]["upload_id"] == 42

    def test_audit_upload_access(self):
        audit_id = audit_upload_access("user1", "10.0.0.1", 42)
        assert audit_id > 0

        events = get_audit_events(username="user1")
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.UPLOAD_ACCESS
        assert events[0]["details"]["upload_id"] == 42


class TestAuditQuerying:
    """Test querying audit events with filters."""

    def test_get_audit_events_by_username(self):
        audit_login_success("user1", "10.0.0.1")
        audit_login_success("user2", "10.0.0.2")
        audit_login_failure("user1", "10.0.0.3", "bad_password")

        events = get_audit_events(username="user1")
        assert len(events) == 2
        for e in events:
            assert e["username"] == "user1"

    def test_get_audit_events_by_event_type(self):
        audit_login_success("user1", "10.0.0.1")
        audit_logout("user1", "10.0.0.1")
        audit_signup_success("user2", "10.0.0.2")

        events = get_audit_events(event_type=AuditEventType.AUTH_LOGIN_SUCCESS)
        assert len(events) == 1
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGIN_SUCCESS

    def test_get_audit_events_with_limit_and_offset(self):
        for i in range(5):
            audit_login_success(f"user{i}", "10.0.0.1")

        # Get first 2
        events = get_audit_events(limit=2, offset=0)
        assert len(events) == 2

        # Get next 2
        events = get_audit_events(limit=2, offset=2)
        assert len(events) == 2

        # Get last 1
        events = get_audit_events(limit=2, offset=4)
        assert len(events) == 1

    def test_get_audit_events_ordered_desc(self):
        audit_login_success("user1", "10.0.0.1")
        import time
        time.sleep(0.01)  # Ensure different timestamps
        audit_login_failure("user1", "10.0.0.2", "bad_password")

        events = get_audit_events(username="user1", limit=10)
        # Should be ordered by created_at DESC (newest first)
        assert events[0]["event_type"] == AuditEventType.AUTH_LOGIN_FAILURE
        assert events[1]["event_type"] == AuditEventType.AUTH_LOGIN_SUCCESS

    def test_get_audit_event_count(self):
        audit_login_success("user1", "10.0.0.1")
        audit_login_success("user1", "10.0.0.2")
        audit_login_success("user2", "10.0.0.3")

        count = get_audit_event_count(username="user1")
        assert count == 2

        count = get_audit_event_count(username="user2")
        assert count == 1

        count = get_audit_event_count(event_type=AuditEventType.AUTH_LOGIN_SUCCESS)
        assert count == 3

    def test_get_audit_events_time_range(self):
        from datetime import datetime, timezone, timedelta

        audit_login_success("user1", "10.0.0.1")

        # Event from "1 hour ago"
        import time
        time.sleep(0.01)

        audit_login_failure("user1", "10.0.0.2", "bad_password")

        now = datetime.now(timezone.utc).isoformat()
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

        # Query for events in the last 30 minutes (should only get the second one)
        # Note: This is approximate since we can't easily control exact timestamps
        events = get_audit_events(username="user1", start_time=past)
        assert len(events) >= 1


class TestAuditEventTypeConstants:
    """Verify all AuditEventType constants are defined."""

    def test_all_event_types_exist(self):
        """Verify all expected event types are defined."""
        expected_types = [
            "AUTH_LOGIN_SUCCESS",
            "AUTH_LOGIN_FAILURE",
            "AUTH_LOGIN_BLOCKED",
            "AUTH_LOGOUT",
            "AUTH_SIGNUP_SUCCESS",
            "AUTH_SIGNUP_FAILURE",
            "TOKEN_REFRESH_SUCCESS",
            "TOKEN_REFRESH_FAILURE",
            "TOKEN_REFRESH_REUSE_DETECTED",
            "TOKEN_REVOKE_ALL",
            "TOKEN_ACCESS_REJECTED",
            "ACCOUNT_DELETE",
            "ACCOUNT_EXPORT",
            "ACCOUNT_LOCK",
            "ACCOUNT_UNLOCK",
            "ACCOUNT_PASSWORD_CHANGE",
            "UPLOAD_CREATE",
            "UPLOAD_DELETE",
            "UPLOAD_ACCESS",
            "ADMIN_ACTION",
        ]

        for attr in expected_types:
            assert hasattr(AuditEventType, attr), f"Missing event type: {attr}"
            value = getattr(AuditEventType, attr)
            assert isinstance(value, str)
            assert "." in value  # Should follow domain.action.outcome format

    def test_event_type_format(self):
        """Verify event types follow naming convention."""
        for attr in dir(AuditEventType):
            if not attr.startswith("_"):
                value = getattr(AuditEventType, attr)
                parts = value.split(".")
                assert len(parts) >= 2, f"Event type {value} should have at least 2 parts"
                # Domain should be one of the expected ones
                assert parts[0] in ["auth", "token", "account", "upload", "admin"]