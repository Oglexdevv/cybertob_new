# 🧠 WEB SEARCH TOOL — SearXNG
#
# This is what lets Cybertob answer questions its local model doesn't
# know or gets wrong, by pulling in real, current web results instead
# of guessing from training data alone.
#
# SearXNG is a free, self-hosted metasearch engine that aggregates
# results from multiple search engines (Google, Bing, DuckDuckGo, etc.)
# without requiring an API key. It returns clean JSON results suitable
# for feeding directly to an AI.

import httpx
import urllib.parse

from backend.core.config import SEARXNG_URL, SEARXNG_ENGINES
from backend.core.logger import log, text_fingerprint

# Default search parameters
_DEFAULT_CATEGORIES = "general"
_DEFAULT_LANGUAGE = "en"
_DEFAULT_SAFESEARCH = 1  # 0=off, 1=moderate, 2=strict
_DEFAULT_TIME_RANGE = ""  # empty=all time, day, week, month, year

# SearXNG requires a User-Agent header, otherwise it returns empty results
_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def search_web(query: str, count: int = 5, *, force_fresh: bool = False, time_sensitive: bool = False):
    """
    Returns a list of {title, snippet, url} dicts, or None if search
    isn't configured or the request fails. Callers should treat None as
    "search unavailable right now" and fall back gracefully — never
    crash the chat over a failed search.

    Args:
        query: Search query string
        count: Max results to return
        force_fresh: If True, use time_range=week for fresher results
                     (for time-sensitive queries like news)
        time_sensitive: If True, same as force_fresh but also signals the
                        caller that this was a time-sensitive search.
    """
    if not SEARXNG_URL:
        log("Web search requested but SEARXNG_URL is not set — skipping", level="warning")
        return None

    # Build SearXNG search URL
    base_url = SEARXNG_URL.rstrip("/")
    search_endpoint = f"{base_url}/search"

    # For time-sensitive queries (news, current events), restrict to recent results
    time_range = _DEFAULT_TIME_RANGE
    if force_fresh or time_sensitive:
        time_range = "week"  # Results from the last week

    params = {
        "q": query,
        "format": "json",
        "categories": _DEFAULT_CATEGORIES,
        "language": _DEFAULT_LANGUAGE,
        "safesearch": _DEFAULT_SAFESEARCH,
        "pageno": 1,
    }
    if time_range:
        params["time_range"] = time_range
    if SEARXNG_ENGINES:
        params["engines"] = ",".join(SEARXNG_ENGINES)

    try:
        response = httpx.get(
            search_endpoint, params=params, timeout=15.0, headers=_DEFAULT_HEADERS
        )
        response.raise_for_status()
        data = response.json()

        results = []

        # First, try regular results
        for item in data.get("results", [])[:count]:
            # SearXNG returns 'content' as the snippet, 'title' and 'url' as expected
            results.append({
                "title": item.get("title", ""),
                "snippet": item.get("content", ""),
                "url": item.get("url", ""),
            })

        # Fallback: if no regular results, check infoboxes (Wikipedia summaries)
        # This happens when search engines fail but Wikipedia has a direct match
        if not results:
            for infobox in data.get("infoboxes", [])[:count]:
                title = infobox.get("infobox", "")
                content = infobox.get("content", "")
                url = ""
                urls = infobox.get("urls", [])
                if urls:
                    url = urls[0].get("url", "")
                if title and content:
                    results.append({
                        "title": title,
                        "snippet": content,
                        "url": url,
                    })

        # Log unresponsive engines for debugging. The query itself never
        # goes to the log: it can reveal health, location or personal
        # interests. The fingerprint is enough to correlate failures.
        unresponsive = data.get("unresponsive_engines", [])
        if unresponsive:
            log(
                f"SearXNG unresponsive engines for query "
                f"({text_fingerprint(query)}): {unresponsive}",
                level="warning",
            )

        return results if results else None

    except httpx.HTTPStatusError as e:
        # Not str(e): httpx error messages embed the full request URL,
        # including the ?q= search terms.
        log(f"SearXNG search failed: HTTP {e.response.status_code}", level="error")
        return None
    except Exception as e:
        log(f"SearXNG search failed: {type(e).__name__}", level="error")
        return None