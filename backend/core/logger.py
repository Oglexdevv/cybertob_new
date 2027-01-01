import hashlib
import ipaddress
import logging
import re
from logging.handlers import RotatingFileHandler
import os

from backend.core.config import LOG_FILE

# Before: log() just called print(), which means every log line vanished
# the moment the terminal closed. That's fine for a demo, useless for
# actually debugging a running server days later.
#
# Now: logs go to both the console (so `uvicorn` output still shows them
# live) AND to a rotating file on disk. "Rotating" means once the file
# hits 5MB, it's renamed and a fresh one starts — so logs never grow
# forever and eat up disk space.
#
# The path comes from config.LOG_FILE (default backend/data/cybertob.log)
# so the test suite can point at a throwaway file. Before that setting
# existed, every pytest run appended fake signups and expected-error
# events to the live log and made real incident analysis noisier.
#
# Security: all log messages pass through a redaction filter that strips
# IPs, tokens, passwords, API keys, and other sensitive data before
# they hit disk or console. This prevents accidental secret leakage in logs.

_LOG_FILE = LOG_FILE
_LOG_DIR = os.path.dirname(_LOG_FILE) or "."

os.makedirs(_LOG_DIR, exist_ok=True)


class RedactionFilter(logging.Filter):
    """Filter that redacts sensitive information from log records."""

    # IPv4 addresses
    IP_PATTERN = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')

    # IPv6 candidates. A plain regex cannot tell an address from a clock
    # time ("14:52:38"), so each candidate is validated with the standard
    # library parser and only real addresses are replaced. Cloudflare
    # forwards IPv6 client addresses, and the old filter only knew IPv4,
    # so those reached the live log even though the privacy policy says
    # IP addresses are redacted.
    IPV6_CANDIDATE = re.compile(
        r'(?<![0-9A-Za-z])'
        r'([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})'
        r'(?![0-9A-Za-z])'
    )

    # Bearer tokens (JWTs, API keys in Authorization header)
    BEARER_PATTERN = re.compile(r'(Bearer\s+)([A-Za-z0-9\-._~+/]+=*)', re.IGNORECASE)

    # Generic API keys / tokens (common patterns)
    API_KEY_PATTERN = re.compile(
        r'(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)'
        r'["\s:=]+([A-Za-z0-9\-._~+/]{20,})',
        re.IGNORECASE
    )

    # Password fields in JSON/logs - capture key name in group 1, value in group 2
    PASSWORD_PATTERN = re.compile(
        r'("password"|"pwd"|"passwd"|"secret")\s*:\s*"([^"]+)"',
        re.IGNORECASE
    )

    # Email addresses (privacy)
    EMAIL_PATTERN = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b')

    # Credit card numbers (basic Luhn-agnostic pattern)
    CARD_PATTERN = re.compile(r'\b(?:\d[ -]*?){13,16}\b')

    # AWS keys
    AWS_KEY_PATTERN = re.compile(r'(?:AKIA|ASIA)[A-Z0-9]{16}')

    # Generic long hex/base64 strings that look like secrets (32+ chars)
    SECRET_PATTERN = re.compile(r'\b[A-Za-z0-9+/=]{32,}\b')

    def filter(self, record: logging.LogRecord) -> bool:
        # Redact the message
        if isinstance(record.msg, str):
            record.msg = self._redact(record.msg)

        # Also redact args if they're strings
        if record.args:
            record.args = tuple(
                self._redact(arg) if isinstance(arg, str) else arg
                for arg in record.args
            )

        return True

    def _redact(self, text: str) -> str:
        # Order matters: more specific patterns first
        text = self.PASSWORD_PATTERN.sub(r'\1: "[REDACTED]"', text)
        text = self.BEARER_PATTERN.sub(r'\1[REDACTED]', text)
        text = self.API_KEY_PATTERN.sub(r'\1[REDACTED]', text)
        text = self.AWS_KEY_PATTERN.sub('[REDACTED_AWS_KEY]', text)
        text = self.CARD_PATTERN.sub('[REDACTED_CARD]', text)
        text = self.EMAIL_PATTERN.sub('[REDACTED_EMAIL]', text)
        text = self.IP_PATTERN.sub('[REDACTED_IP]', text)
        text = self.IPV6_CANDIDATE.sub(self._redact_ipv6, text)
        # Generic secret pattern last (catches anything we missed)
        text = self.SECRET_PATTERN.sub('[REDACTED_SECRET]', text)
        return text

    @staticmethod
    def _redact_ipv6(match: "re.Match") -> str:
        """Replace a colon-hex run only if it parses as a real IPv6 address.

        This is what keeps clock times ("14:52:38") and ratios ("1:2:3")
        readable while still removing a client's IPv6 address.
        """
        candidate = match.group(1)
        try:
            ipaddress.IPv6Address(candidate)
        except ValueError:
            return candidate
        return "[REDACTED_IP]"


_logger = logging.getLogger("cybertob")
_logger.setLevel(logging.INFO)

# Add redaction filter to the logger itself (catches all handlers)
_logger.addFilter(RedactionFilter())

if not _logger.handlers:  # avoid duplicate handlers if this module reloads
    formatter = logging.Formatter(
        "[Cybertob %(asctime)s] %(levelname)s %(message)s"
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        _LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3
    )
    file_handler.setFormatter(formatter)

    _logger.addHandler(console_handler)
    _logger.addHandler(file_handler)


def text_fingerprint(value: str) -> str:
    """Describe user-supplied text without recording the text itself.

    Search queries, location names and the claims being fact-checked are
    private. A log line still needs to say *that* something failed and
    whether two failures concerned the same input, so this returns only
    the length plus a short SHA-256 prefix. The hash is one-way and the
    short form is not usable as a lookup table for normal queries.
    """
    digest = hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:12]
    return f"len={len(value)} id={digest}"


def log(message: str, level: str = "info"):
    """Drop-in replacement for the old print-based log().
    level can be 'info', 'warning', or 'error'."""
    getattr(_logger, level, _logger.info)(message)
