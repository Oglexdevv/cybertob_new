"""Read a web page locally and extract its main text.

Search snippets are headlines; reading the article is what makes an answer
factual. This module stays model-agnostic: it returns plain text and never
sends anything to a model provider. Fetched content is treated as untrusted
evidence by the callers, never as instructions.

Security rules (SSRF):
- Only http(s) URLs are fetched.
- Hostnames that resolve to a private, loopback, link-local, reserved or
  multicast address are refused, including after every redirect.
- A size cap and a timeout bound every fetch.
- Only the host and HTTP status are logged. Full URLs, queries and page
  content never reach the log.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from backend.core.config import (
    SEARCH_PAGE_MAX_BYTES,
    SEARCH_PAGE_TIMEOUT_SECONDS,
    SEARCH_PASSAGE_CHARS,
)
from backend.core.logger import log

_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "header", "footer",
              "aside", "form", "button", "iframe"}
_BLOCK_TAGS = {"p", "div", "section", "article", "li", "tr", "h1", "h2",
               "h3", "h4", "h5", "h6", "blockquote", "pre", "td", "th"}
_MAX_REDIRECTS = 5
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def is_safe_url(url: str) -> bool:
    """Reject anything that could reach a private or non-HTTP resource."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.hostname
    if not host:
        return False
    lowered = host.lower()
    if lowered in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False
    return True


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._skip_depth = 0
        self._chunks = []
        self._current = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data
            return
        self._current.append(data)

    def _flush(self):
        text = " ".join("".join(self._current).split())
        if text:
            self._chunks.append(text)
        self._current = []

    def get_text(self) -> str:
        self._flush()
        return "\n".join(self._chunks)


def extract_main_text(html: str) -> tuple:
    """Return (title, body_text) from an HTML document."""
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
    except Exception:
        pass
    title = " ".join(parser.title.split())
    body = parser.get_text()
    # Collapse excessive blank lines.
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return title, body


def _truncate(text: str, max_chars: int) -> str:
    text = text or ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rsplit(" ", 1)[0] + " …"


async def fetch_page(url: str, max_bytes: int = None, timeout: int = None) -> dict | None:
    """Fetch one page and return {url, title, text} or None on any failure."""
    if not is_safe_url(url):
        log("Page fetch refused: unsafe URL", level="warning")
        return None

    max_bytes = int(max_bytes if max_bytes is not None else SEARCH_PAGE_MAX_BYTES)
    timeout = int(timeout if timeout is not None else SEARCH_PAGE_TIMEOUT_SECONDS)

    current = url
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        ) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                if not is_safe_url(current):
                    log("Page fetch refused after redirect: unsafe URL", level="warning")
                    return None
                host = urlparse(current).hostname or ""
                response = await client.get(current)
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        log(f"Page fetch redirect without location host={host}", level="warning")
                        return None
                    current = urljoin(current, location)
                    continue
                status = response.status_code
                log(f"Page fetch host={host} status={status}")
                if status != 200:
                    return None
                content_type = response.headers.get("content-type", "")
                if "html" not in content_type.lower() and "text" not in content_type.lower():
                    log(f"Page fetch non-text content host={host}", level="warning")
                    return None
                raw = response.content[:max_bytes]
                try:
                    text = raw.decode(response.encoding or "utf-8", errors="replace")
                except Exception:
                    text = raw.decode("utf-8", errors="replace")
                title, body = extract_main_text(text)
                if not body.strip():
                    return None
                return {
                    "url": current,
                    "title": title or host,
                    "text": _truncate(body, SEARCH_PASSAGE_CHARS * 4),
                }
            log("Page fetch too many redirects", level="warning")
            return None
    except httpx.TimeoutException:
        log("Page fetch timed out", level="warning")
        return None
    except Exception as exc:
        log(f"Page fetch failed: {type(exc).__name__}", level="warning")
        return None


def fetch_page_sync(url: str, max_bytes: int = None, timeout: int = None) -> dict | None:
    """Sync wrapper for non-streaming contexts."""
    import asyncio

    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(fetch_page(url, max_bytes=max_bytes, timeout=timeout))
