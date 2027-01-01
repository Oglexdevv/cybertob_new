"""The login screen must survive a blocked Turnstile and fit a phone.

The owner's report on 2026-11-15: "captcha doesn't appear in cybertob.com
which leads to people not being able to login". The root cause was outside
this repo (a second, edge-added Content-Security-Policy header), but the
app made it impossible to diagnose: an empty widget area, a generic
"complete the captcha" message, and no retry. These tests lock in the
resilience changes and the mobile layout fix.
"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _read(name: str) -> str:
    return (PROJECT_ROOT / "frontend" / name).read_text(encoding="utf-8")


def test_turnstile_loader_does_not_race_the_app_bundle():
    html = _read("index.html")
    # `onload=` in the loader URL requires a global that app.js defines, but
    # the async script can finish first. Cloudflare then warned that
    # 'onTurnstileLoad' was undefined and never rendered the widget.
    assert "onload=onTurnstileLoad" not in html
    assert 'render=explicit' in html
    app = _read("app.js")
    assert "window.onTurnstileLoad" not in app
    assert "function waitForTurnstile(" in app
    assert "await waitForTurnstile(" in app


def test_turnstile_failure_is_visible_and_retryable():
    app = _read("app.js")
    assert "function showTurnstileUnavailable(" in app
    assert "Human verification could not load" in app
    assert "Try again" in app
    # A second render into the same container is rejected by Turnstile.
    assert "if (turnstileWidgetId !== null) return;" in app


def test_turnstile_widget_matches_the_card_width():
    app = _read("app.js")
    assert 'theme: "dark"' in app
    assert 'available < 300 ? "compact" : "flexible"' in app
    css = _read("style.css")
    assert "#turnstile-container" in css
    assert "max-width: 100%" in css


def test_auth_screen_centres_safely_on_mobile():
    css = _read("style.css")
    auth_block = css.split("#auth-view {", 1)[1].split("}", 1)[0]
    assert "100dvh" in auth_block
    assert "align-items: safe center;" in auth_block
    assert "max-height: 92dvh;" in css
    # A phone keeps a gutter but leaves room for the 300px widget.
    mobile = css.split("@media (max-width: 520px) {", 1)[1]
    assert "#auth-view { padding: 20px 12px; }" in mobile
    assert ".auth-card { padding: 24px 18px 22px; }" in mobile


def test_login_failures_have_human_wording():
    app = _read("app.js")
    assert "Please complete the human verification check." in app
    assert "Could not reach the server. Please refresh the page and try again." in app
    assert "Please complete the captcha." not in app
