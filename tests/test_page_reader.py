"""Web page reading: extraction and SSRF guards.

No live network: every fetch uses an in-memory httpx transport.
"""

import ipaddress
import socket

import httpx
import pytest

from backend.core import page_reader


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client_factory(handler):
    def factory(*args, **kwargs):
        transport = httpx.MockTransport(handler)
        kwargs.pop("transport", None)
        return _REAL_ASYNC_CLIENT(transport=transport, **kwargs)

    return factory

    return factory


def test_extract_main_text_strips_scripts_and_keeps_paragraphs():
    html = """
    <html><head><title>Doc title</title>
    <script>alert('x')</script></head>
    <body><nav>menu</nav><p>First paragraph.</p><p>Second paragraph.</p></body></html>
    """
    title, text = page_reader.extract_main_text(html)
    assert title == "Doc title"
    assert "First paragraph." in text
    assert "Second paragraph." in text
    assert "alert" not in text
    assert "menu" not in text


def test_is_safe_url_rejects_non_http_and_loopback():
    assert page_reader.is_safe_url("file:///etc/passwd") is False
    assert page_reader.is_safe_url("ftp://example.com/x") is False
    assert page_reader.is_safe_url("http://localhost/x") is False
    assert page_reader.is_safe_url("http://127.0.0.1/x") is False


def test_is_safe_url_rejects_private_resolution(monkeypatch):
    def fake_getaddrinfo(host, port):
        return [(None, None, None, None, ("10.0.0.5", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    assert page_reader.is_safe_url("http://example.com/x") is False


def test_fetch_page_returns_extracted_text(monkeypatch):
    def handler(request):
        return httpx.Response(
            200,
            text="<html><head><title>T</title></head><body><p>Hello world.</p></body></html>",
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr(
        page_reader.httpx, "AsyncClient", _client_factory(handler)
    )
    page = page_reader.fetch_page_sync("http://example.com/page")
    assert page is not None
    assert page["title"] == "T"
    assert "Hello world." in page["text"]
    assert page["url"] == "http://example.com/page"


def test_fetch_page_refuses_redirect_to_private(monkeypatch):
    def handler(request):
        if str(request.url) == "http://example.com/start":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        return httpx.Response(200, text="secret", headers={"content-type": "text/html"})

    monkeypatch.setattr(
        page_reader.httpx, "AsyncClient", _client_factory(handler)
    )
    # is_safe_url is called on the redirect target; localhost is rejected.
    page = page_reader.fetch_page_sync("http://example.com/start")
    assert page is None


def test_fetch_page_returns_none_on_http_error(monkeypatch):
    def handler(request):
        return httpx.Response(404, text="nope", headers={"content-type": "text/html"})

    monkeypatch.setattr(
        page_reader.httpx, "AsyncClient", _client_factory(handler)
    )
    assert page_reader.fetch_page_sync("http://example.com/missing") is None
