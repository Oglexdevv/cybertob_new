"""Tool: read a web page and return its main text.

A small model often fails to call this on its own, so callers also ground
the answer from the page directly when the user pastes a link. The tool
exists for the model's own use and for explicit "read this link" requests.
"""

import asyncio

from backend.core.page_reader import fetch_page, fetch_page_sync


async def read_url_tool(url: str) -> str:
    page = await fetch_page(url)
    if not page:
        return "[error] I couldn't read that page."
    return (
        f"Page title: {page['title']}\n"
        f"URL: {page['url']}\n\n"
        f"{page['text']}"
    )


def read_url_tool_sync(url: str) -> str:
    page = fetch_page_sync(url)
    if not page:
        return "[error] I couldn't read that page."
    return (
        f"Page title: {page['title']}\n"
        f"URL: {page['url']}\n\n"
        f"{page['text']}"
    )
