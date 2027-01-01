# 🧠 Private-beta index controls (Tier 0)
#
# The beta is invite-only and should not show up in search engines. The
# reliable signal is the X-Robots-Tag response header; robots.txt is
# advisory and Cloudflare's managed robots.txt can override it. Both are
# locked in here.

import backend.main as main_module


def test_every_response_carries_noindex_during_the_private_beta(client):
    for path in ("/", "/health", "/config", "/static/app.js"):
        response = client.get(path)
        value = response.headers.get("X-Robots-Tag", "")

        assert "noindex" in value, path
        assert "nofollow" in value, path
        assert "noarchive" in value, path


def test_robots_txt_allows_public_pages_but_not_private_ones(client):
    response = client.get("/robots.txt")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "User-agent: *" in response.text
    # Public pages are readable by people and by AI assistants.
    assert "Allow: /$" in response.text
    assert "Allow: /privacy" in response.text
    assert "Allow: /terms" in response.text
    # Everything that needs a session stays uncrawlable, so no account or
    # chat data can leak through a crawler.
    for path in ("/chat", "/account", "/admin", "/upload", "/login"):
        assert f"Disallow: {path}" in response.text, path


def test_security_txt_is_absent_without_a_contact(client):
    """No public mailbox exists yet, so do not advertise one.

    An RFC 9116 file whose Contact address bounces is worse than no file:
    a researcher believes the report arrived when it did not.
    """
    response = client.get("/.well-known/security.txt")
    assert response.status_code == 404
    assert "security@" not in response.text


def test_security_txt_publishes_a_contact_when_configured(client, monkeypatch):
    import backend.main as main_module

    monkeypatch.setattr(
        main_module, "SECURITY_CONTACT_EMAIL", "security@example.test"
    )
    response = client.get("/.well-known/security.txt")

    assert response.status_code == 200
    assert "Contact: mailto:security@example.test" in response.text
    assert "Canonical: https://cybertob.com/.well-known/security.txt" in response.text
    assert "Expires:" in response.text


def test_noindex_can_be_turned_off_deliberately(client, monkeypatch):
    monkeypatch.setattr(main_module, "PRIVATE_BETA_NOINDEX", False)

    response = client.get("/")
    assert "X-Robots-Tag" not in response.headers

    robots = client.get("/robots.txt")
    assert "Allow: /$" in robots.text
    assert "Disallow: /chat" in robots.text
