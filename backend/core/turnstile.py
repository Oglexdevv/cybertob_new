# 🧠 CLOUDFLARE TURNSTILE CAPTCHA
#
# Privacy-friendly CAPTCHA verification for signup and login endpoints.
# Cloudflare Turnstile is free, doesn't use cookies for tracking, and
# works without JavaScript challenges in most cases (uses browser signals).
#
# Get keys from: https://dash.cloudflare.com/ → Turnstile
# - Site key: public, included in frontend HTML
# - Secret key: private, used server-side to verify tokens
#
# ── Local vs production detection ──────────────────────────────────────
#
# The production sitekey is hostname-locked, so a local browser needs the
# always-passing TEST keys. The hard part is deciding what "local" means:
# the Host header is attacker-controlled. Behind Cloudflare Tunnel every
# request reaches uvicorn from 127.0.0.1, so "peer is loopback" alone
# would also be true for a stranger on the internet who sends
# `Host: localhost`. is_local_request() therefore requires ALL of:
#   1. the TCP peer is actually loopback,
#   2. no Cloudflare/proxy client-IP header is present (cloudflared always
#      adds CF-Connecting-IP), and
#   3. the Host header is a local hostname.
# Anything else is treated as production and verified with the real,
# hostname-locked secret, failing closed.

import httpx
import logging
from typing import Optional

from backend.core.config import (
    TURNSTILE_LOCAL_SECRET_KEY,
    TURNSTILE_SECRET_KEY,
    TURNSTILE_ENABLED,
)
from fastapi import Request

_TURNSTILE_VERIFY_ENDPOINT = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

log = logging.getLogger(__name__)

# Hosts treated as local development (the production hostnames are locked
# to the real sitekey, so localhost gets the TEST sitekey/secret instead).
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0"}

# Loopback peers, plus the fake peer name Starlette's TestClient uses.
# "testclient" is safe to trust because it only exists inside the test
# process — a real HTTP request can never have that peer address.
_LOOPBACK_PEERS = {"127.0.0.1", "::1", "localhost", "testclient"}

# Any of these means the request came through Cloudflare or another proxy,
# even though the TCP peer is loopback (cloudflared connects locally).
_PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "x-real-ip")


def is_local_host(host: Optional[str]) -> bool:
    """True if the Host header points at a local development server."""
    if not host:
        return False
    bare = host.split(":")[0].strip().lower()
    bare = bare.strip("[]")  # ::1 sometimes bracketed
    return bare in _LOCAL_HOSTS or bare == "::1"


def is_local_request(request: Optional[Request]) -> bool:
    """True only for a genuine loopback request that did not come via a proxy.

    Used to pick the TEST Turnstile keys and to keep the API base URL
    relative in the served HTML. A remote client cannot satisfy all three
    conditions, so it can never opt itself into the local test keys.
    """
    if request is None:
        return False

    # 1. Proxy/Cloudflare headers — presence means the request travelled
    #    over the internet even though cloudflared dials us locally.
    for header in _PROXY_HEADERS:
        if request.headers.get(header):
            return False

    # 2. The TCP peer must be loopback.
    client = getattr(request, "client", None)
    peer = (getattr(client, "host", "") or "").strip().lower()
    if peer not in _LOOPBACK_PEERS:
        return False

    # 3. And the browser must actually be asking for a local hostname.
    return is_local_host(request.headers.get("host"))


def _get_secret_for_request(request: Optional[Request]) -> str:
    """Pick the right secret: TEST secret for real local requests only."""
    if TURNSTILE_LOCAL_SECRET_KEY and is_local_request(request):
        return TURNSTILE_LOCAL_SECRET_KEY
    return TURNSTILE_SECRET_KEY


def _get_client_ip(request: Request) -> Optional[str]:
    """Extract client IP from Cloudflare headers or direct connection."""
    # Cloudflare sends the real client IP in CF-Connecting-IP header
    cf_ip = request.headers.get("CF-Connecting-IP")
    if cf_ip:
        return cf_ip.strip()
    # Fallback to X-Forwarded-For (first IP)
    xff = request.headers.get("X-Forwarded-For")
    if xff:
        return xff.split(",")[0].strip()
    # Fallback to X-Real-IP
    xri = request.headers.get("X-Real-IP")
    if xri:
        return xri.strip()
    # Last resort: direct connection
    if request.client:
        return request.client.host
    return None


def verify_turnstile_token(token: str, request: Optional[Request] = None, remote_ip: Optional[str] = None) -> bool:
    """
    Verify a Turnstile token with Cloudflare. FAIL CLOSED.

    Args:
        token: The token from cf-turnstile-response form field
        request: FastAPI Request object (preferred, extracts CF-Connecting-IP)
        remote_ip: Client IP address (fallback if request not provided)

    Returns:
        True if token is valid, False otherwise
    """
    # FAIL CLOSED: If Turnstile is disabled, allow (no captcha needed)
    if not TURNSTILE_ENABLED:
        return True

    # FAIL CLOSED: Missing secret key = fail
    secret = _get_secret_for_request(request)
    if not secret:
        log.error("Turnstile enabled but secret key missing")
        return False

    # FAIL CLOSED: Empty token = fail
    if not token:
        log.warning("Turnstile token is empty")
        return False

    # Determine IP: prefer request headers (CF-Connecting-IP), then remote_ip, then None
    ip = None
    if request is not None:
        ip = _get_client_ip(request)
    if not ip and remote_ip:
        ip = remote_ip

    data = {
        "secret": secret,
        "response": token,
    }
    if ip:
        data["remoteip"] = ip

    try:
        r = httpx.post(_TURNSTILE_VERIFY_ENDPOINT, data=data, timeout=10.0)
        result = r.json()
        if not result.get("success"):
            log.warning("Turnstile failed: %s", result.get("error-codes"))
        return bool(result.get("success"))
    except Exception:
        log.exception("Turnstile verify error")
        return False
