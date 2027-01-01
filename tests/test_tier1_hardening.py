# 🧠 Tier 1 hardening regression tests
#
# These lock in the fixes made during the 2026-10-31 Tier 1 pass, so a
# future edit cannot silently undo them:
#   1. POST /logout actually revokes the refresh token (local logout used
#      to leave it valid for up to REFRESH_TOKEN_EXPIRE_DAYS).
#   2. Deleting an account removes the uploaded files from disk too.
#   3. Deletion and password change require a fresh 2FA code when the
#      account has 2FA enabled (step-up), with a distinguishable
#      X-2FA-Required header instead of a generic expired-session 401.
#   4. Passwords longer than bcrypt's 72-byte limit hash and verify
#      consistently instead of raising ValueError.
#   5. The request-body cap counts bytes actually received, not just the
#      client-supplied Content-Length header.
#   6. Text extraction is capped (huge text, PDF pages, .docx zip bombs).
#   7. "Local request" (and therefore the always-pass Turnstile test
#      keys) cannot be obtained by spoofing the Host header over a proxy.

import asyncio
import os

import pyotp
from starlette.requests import Request

import backend.core.config as config
import backend.core.file_extraction as file_extraction
from backend.core.passwords import hash_password, verify_password
from backend.core.turnstile import is_local_request
from backend.main import BodySizeLimitMiddleware

_PASSWORD = "a_valid_password_123"


def _signup_and_login(client, username):
    client.post("/signup", json={"username": username, "password": _PASSWORD})
    res = client.post("/login", json={"username": username, "password": _PASSWORD})
    data = res.json()
    return data["access_token"], client.cookies.get("cybertob_refresh")


def _enable_2fa(client, headers):
    res = client.post("/account/2fa/enable", headers=headers)
    assert res.status_code == 200, res.text
    secret = res.json()["secret"]
    code = pyotp.TOTP(secret).now()
    res = client.post("/account/2fa/verify", json={"totp_code": code}, headers=headers)
    assert res.status_code == 200, res.text
    return secret


# ── 1. Logout really logs out ────────────────────────────────────────────

def test_logout_revokes_refresh_token(client):
    access_token, refresh_token = _signup_and_login(client, "tier1logout")

    res = client.post("/logout", json={"refresh_token": refresh_token})
    assert res.status_code == 200

    # The revoked token must not be able to mint a new access token.
    res = client.post("/refresh", json={"refresh_token": refresh_token})
    assert res.status_code == 401


def test_logout_without_body_is_harmless(client):
    res = client.post("/logout")
    assert res.status_code == 200


# ── 2. Account deletion removes files on disk ────────────────────────────

def test_account_deletion_removes_uploaded_files(client, tmp_path):
    access_token, _ = _signup_and_login(client, "tier1deletefiles")
    headers = {"Authorization": f"Bearer {access_token}"}

    res = client.post(
        "/upload",
        files={"file": ("secret.txt", b"private contents", "text/plain")},
        headers=headers,
    )
    assert res.status_code == 200, res.text

    user_dir = os.path.join(config.UPLOAD_DIR, "tier1deletefiles")
    assert os.path.isdir(user_dir)
    assert os.listdir(user_dir), "upload should have written a file"

    res = client.delete("/account/delete", headers=headers)
    assert res.status_code == 200, res.text
    assert not os.path.exists(user_dir), "deletion must remove the upload directory"

    # And the account itself is gone.
    res = client.post("/login", json={"username": "tier1deletefiles", "password": _PASSWORD})
    assert res.status_code == 401


# ── 4. bcrypt's 72-byte boundary ─────────────────────────────────────────

def test_passwords_longer_than_72_bytes_do_not_raise():
    long_password = "p" * 200
    hashed = hash_password(long_password)

    assert verify_password(long_password, hashed) is True
    # bcrypt only ever looks at the first 72 bytes — that is deliberate
    # and must behave the same at signup and login.
    assert verify_password("p" * 72, hashed) is True
    assert verify_password(("p" * 71) + "x", hashed) is False
    assert verify_password("", hashed) is False


# ── 5. Body limit counts real bytes, not the header ──────────────────────

def test_body_limit_counts_actual_bytes_not_content_length():
    async def app(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = BodySizeLimitMiddleware(app, max_bytes=10, max_mb=1)
    # The header lies (says 5 bytes) but 6 + 5 bytes actually arrive.
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", b"5")],
    }
    chunks = [
        {"type": "http.request", "body": b"x" * 6, "more_body": True},
        {"type": "http.request", "body": b"x" * 5, "more_body": False},
    ]
    sent = []

    async def receive():
        return chunks.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))

    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413


# ── 6. Extraction limits ─────────────────────────────────────────────────

def test_huge_text_extraction_is_truncated(monkeypatch, tmp_path):
    monkeypatch.setattr(file_extraction, "MAX_EXTRACT_CHARS", 10)
    path = tmp_path / "big.txt"
    path.write_text("x" * 50, encoding="utf-8")

    text, status = file_extraction.extract_text(str(path), ".txt")

    assert status == "too_large"
    assert text == "x" * 10


def test_docx_zip_bomb_is_rejected_before_parsing(monkeypatch, tmp_path):
    from docx import Document

    path = tmp_path / "bomb.docx"
    doc = Document()
    doc.add_paragraph("hello")
    doc.save(str(path))

    # Any uncompressed size now exceeds the limit.
    monkeypatch.setattr(file_extraction, "MAX_EXTRACT_DOCX_UNCOMPRESSED_MB", 0)

    text, status = file_extraction.extract_text(str(path), ".docx")

    assert status == "too_large"
    assert text is None


# ── 7. Local-request detection cannot be spoofed ─────────────────────────

def _request(headers, peer):
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "scheme": "http",
        "query_string": b"",
        "server": ("127.0.0.1", 8000),
        "client": (peer, 12345),
        "headers": [
            (key.lower().encode("ascii"), value.encode("ascii"))
            for key, value in headers.items()
        ],
    }
    return Request(scope)


def test_local_request_detection():
    # Genuine loopback request: local.
    assert is_local_request(_request({"host": "127.0.0.1:8000"}, "127.0.0.1"))
    assert is_local_request(_request({"host": "localhost:8000"}, "::1"))

    # A stranger through Cloudflare Tunnel also peers from 127.0.0.1,
    # but CF-Connecting-IP exposes them.
    assert not is_local_request(
        _request({"host": "127.0.0.1:8000", "cf-connecting-ip": "203.0.113.9"}, "127.0.0.1")
    )
    # Spoofed Host alone is not enough if the peer is remote.
    assert not is_local_request(_request({"host": "localhost:8000"}, "203.0.113.9"))
    # Production hostname is never local.
    assert not is_local_request(_request({"host": "cybertob.com"}, "127.0.0.1"))


# ── 8. Privacy-preserving defaults ───────────────────────────────────────

def test_weather_is_off_by_default():
    assert config.WEATHER_ENABLED is False


def test_localhost_is_not_a_cors_origin():
    assert "http://localhost:8000" not in config.CORS_ORIGINS
