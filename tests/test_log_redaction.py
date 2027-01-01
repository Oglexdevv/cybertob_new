# 🧠 Tests for log redaction filter.
# Ensures sensitive data (IPs, tokens, passwords, API keys) never appears in logs.

import logging
import io
from backend.core.logger import RedactionFilter


def test_redaction_filter_ipv4():
    """IPv4 addresses should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="User connected from 192.168.1.100", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "192.168.1.100" not in record.msg
    assert "[REDACTED_IP]" in record.msg


def test_redaction_filter_ipv6():
    """IPv6 addresses should be redacted too.

    Cloudflare forwards IPv6 client addresses. The filter only knew IPv4,
    so a v6 address could reach the live log even though the privacy
    policy says IP addresses are redacted.
    """
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="AUDIT event=auth.login.success user=alice ip=2a06:98c0:3600::103",
        args=(), exc_info=None
    )
    filter_.filter(record)
    assert "2a06:98c0:3600::103" not in record.msg
    assert "[REDACTED_IP]" in record.msg


def test_redaction_filter_ipv6_loopback():
    """The compressed IPv6 loopback form should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="health check from ::1", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "::1" not in record.msg
    assert "[REDACTED_IP]" in record.msg


def test_redaction_keeps_clock_times():
    """IPv6 redaction must not eat timestamps or ratios.

    A colon-hex regex alone matches "14:52:38"; the filter validates each
    candidate with the IP parser so ordinary times stay readable.
    """
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="Backup finished at 2026-11-05 14:52:38 in 45ms (ratio 1:2:3)",
        args=(), exc_info=None
    )
    filter_.filter(record)
    assert record.msg == (
        "Backup finished at 2026-11-05 14:52:38 in 45ms (ratio 1:2:3)"
    )


def test_redaction_filter_bearer_token():
    """Bearer tokens (JWTs) should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="Auth header: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in record.msg
    assert "Bearer [REDACTED]" in record.msg


def test_redaction_filter_password_in_json():
    """Password fields in JSON should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg='Login attempt: {"username": "user", "password": "secret123"}', args=(), exc_info=None
    )
    filter_.filter(record)
    assert "secret123" not in record.msg
    assert '"password": "[REDACTED]"' in record.msg


def test_redaction_filter_api_key():
    """API key patterns should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg='Config: api_key=sk-abcdefghijklmnopqrstuvwxyz123456', args=(), exc_info=None
    )
    filter_.filter(record)
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in record.msg
    assert "[REDACTED]" in record.msg


def test_redaction_filter_email():
    """Email addresses should be redacted for privacy."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="User registered: alice@example.com", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "alice@example.com" not in record.msg
    assert "[REDACTED_EMAIL]" in record.msg


def test_redaction_filter_aws_key():
    """AWS access keys should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="AWS key: AKIAIOSFODNN7EXAMPLE", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "AKIAIOSFODNN7EXAMPLE" not in record.msg
    assert "[REDACTED_AWS_KEY]" in record.msg


def test_redaction_filter_args():
    """Filter should also redact arguments passed to log record."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="User %s logged in from %s", args=("alice@example.com", "10.0.0.5"), exc_info=None
    )
    filter_.filter(record)
    assert "alice@example.com" not in str(record.args)
    assert "10.0.0.5" not in str(record.args)
    assert "[REDACTED_EMAIL]" in str(record.args)
    assert "[REDACTED_IP]" in str(record.args)


def test_redaction_filter_long_secrets():
    """Long base64/hex strings that look like secrets should be redacted."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="Session token: aGVsbG93b3JsZGhlbGxvd29ybGRoZWxsb3dvcmxk", args=(), exc_info=None
    )
    filter_.filter(record)
    assert "aGVsbG93b3JsZGhlbGxvd29ybGRoZWxsb3dvcmxk" not in record.msg
    assert "[REDACTED_SECRET]" in record.msg


def test_redaction_preserves_normal_text():
    """Normal log messages should pass through unchanged."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg="Request processed successfully in 45ms", args=(), exc_info=None
    )
    filter_.filter(record)
    assert record.msg == "Request processed successfully in 45ms"


def test_redaction_handles_none_message():
    """Filter should handle None message gracefully."""
    filter_ = RedactionFilter()
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname="", lineno=0,
        msg=None, args=(), exc_info=None
    )
    # Should not crash
    filter_.filter(record)
    assert record.msg is None