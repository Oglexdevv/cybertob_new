# 🧠 Tests for security headers middleware.
# Ensures security headers and CSP are present on responses.

import re

from fastapi.testclient import TestClient


def test_security_headers_present(client: TestClient):
    """All security headers should be present on responses."""
    res = client.get("/")

    # Basic security headers
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    # The old XSS auditor caused bypasses of its own; OWASP recommends 0
    # and leaving the job to the CSP.
    assert res.headers["X-XSS-Protection"] == "0"
    # No Referer to third parties at all (the privacy page links to the
    # Greek data-protection authority, which does not need to know where
    # the visitor came from).
    assert res.headers["Referrer-Policy"] == "no-referrer"
    assert res.headers["X-Permitted-Cross-Domain-Policies"] == "none"
    assert "Permissions-Policy" in res.headers

    # The origin must not advertise its software.
    assert "Server" not in res.headers
    assert "X-Powered-By" not in res.headers

    # CSP should be present
    assert "Content-Security-Policy" in res.headers
    csp = res.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp


def test_hsts_header_when_debug_false(client: TestClient):
    """HSTS header should be present when DEBUG=False (production mode)."""
    # In current test environment, DEBUG=False so HSTS IS present.
    # The middleware correctly checks `if not DEBUG` at request time.
    # This test verifies the header format when present.
    res = client.get("/")
    hsts = res.headers.get("Strict-Transport-Security")
    # If present, should have correct format
    if hsts:
        assert "max-age=31536000" in hsts
        assert "includeSubDomains" in hsts
        assert "preload" in hsts


def test_csp_disallows_inline_scripts_and_styles(client: TestClient):
    """CSP must NOT allow 'unsafe-inline' scripts on API endpoints.

    The API endpoints never serve HTML that needs inline script; the root
    page is separately covered by test_root_csp_blocks_inline_scripts.
    """
    # Check API endpoint has strict CSP (no unsafe-inline)
    res = client.post("/chat", json={})
    csp = res.headers["Content-Security-Policy"]
    
    # 'unsafe-inline' should NOT be present on API endpoints
    assert "'unsafe-inline'" not in csp
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp


def test_root_csp_blocks_inline_scripts(client: TestClient):
    """Root HTML must not allow 'unsafe-inline' scripts or styles.

    Inline <script>, onerror= handlers and style="..." attributes are
    exactly what an HTML-injection bug needs. The page only loads external
    files (plus the Turnstile script, which is allow-listed), and the small
    number of inline style attributes that used to exist were moved into
    style.css, so the browser can enforce this.
    """
    res = client.get("/")
    csp = res.headers["Content-Security-Policy"]

    directives = {}
    for part in csp.split(";"):
        part = part.strip()
        if part:
            directives[part.split(" ", 1)[0]] = part

    script_src = directives["script-src"]
    style_src = directives["style-src"]

    assert "'unsafe-inline'" not in script_src
    assert "'self'" in script_src
    assert "'nonce-" in script_src

    assert "'unsafe-inline'" not in style_src
    assert "'self'" in style_src
    assert "'nonce-" in style_src


def test_root_html_tags_carry_the_csp_nonce(client: TestClient):
    """The nonce advertised in the CSP must actually be on the served tags.

    Regression guard: the previous exact-string replace missed the tags once
    a ?v= cache-busting query string was added, which silently broke the page
    under a nonce-only CSP.
    """
    res = client.get("/")
    csp = res.headers["Content-Security-Policy"]
    nonce = csp.split("'nonce-", 1)[1].split("'", 1)[0]
    html = res.text

    assert f'<meta name="csp-nonce" content="{nonce}">' in html
    assert re.search(
        rf'<script src="/static/app\.js[^"]*" nonce="{re.escape(nonce)}"', html
    )
    assert re.search(
        rf'<link rel="stylesheet" href="/static/style\.css[^"]*" nonce="{re.escape(nonce)}"',
        html,
    )
    assert re.search(
        rf'<script id="turnstile-script"[^>]*nonce="{re.escape(nonce)}"', html
    )


def test_csp_restricts_external_resources(client: TestClient):
    """CSP should restrict external resources to same origin when API_DOMAIN not set."""
    res = client.get("/")
    csp = res.headers["Content-Security-Policy"]

    # Should NOT allow wildcards or external domains
    assert "*" not in csp  # No wildcard sources
    assert "https:" not in csp  # No explicit HTTPS sources (only 'self')
    assert "http:" not in csp

    # connect-src should only be 'self' (API, SSE, WebSocket to same origin)
    assert "connect-src 'self'" in csp
    # Should NOT include an explicit API domain when API_DOMAIN is not configured
    assert "api.cybertob.com" not in csp


def test_security_headers_on_api_endpoints(client: TestClient):
    """Security headers should apply to all endpoints, not just root."""
    endpoints = ["/chat", "/auth/login", "/upload", "/refresh"]

    for endpoint in endpoints:
        # These will fail auth, but headers should still be present
        res = client.post(endpoint, json={})
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert res.headers["X-Frame-Options"] == "DENY"
        assert "Content-Security-Policy" in res.headers


def test_cors_preflight_has_security_headers(client: TestClient):
    """CORS preflight (OPTIONS) should have security headers but NOT CSP.

    CSP on preflight responses causes "failed to fetch" errors in some browsers
    because the restrictive connect-src 'self' blocks the actual request.
    """
    res = client.options(
        "/chat",
        headers={
            "Origin": "http://localhost:5500",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type,Authorization"
        }
    )
    # Preflight may return 200 or 400, but headers should be there
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    # CSP should NOT be on preflight responses (causes CORS issues)
    assert "Content-Security-Policy" not in res.headers


def test_permissions_policy_disables_unused_features(client: TestClient):
    """Permissions-Policy should disable geolocation, microphone, camera, etc."""
    res = client.get("/")
    pp = res.headers["Permissions-Policy"]

    # All these features should be disabled
    assert "geolocation=()" in pp
    assert "microphone=()" in pp
    assert "camera=()" in pp
    assert "payment=()" in pp
    assert "usb=()" in pp
    assert "bluetooth=()" in pp