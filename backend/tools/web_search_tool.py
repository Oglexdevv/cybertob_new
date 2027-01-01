# 🧠 Tool: Web Search
# Wrapper around existing search logic for tool calling

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

from backend.tools.web_search import search_web
from backend.core.search_cache import get_cached_results, save_cached_results
from backend.core.search_quota import quota_available, increment_today_count
from backend.core.knowledge_base import get_knowledge_answer, save_knowledge_answer
from backend.core.verification import verify_claims, save_verification_result, format_verification_for_user
from backend.core.config import (
    VERIFICATION_MIN_CONFIDENCE,
    VERIFICATION_ENABLED,
    SEARCH_FETCH_PAGES,
    SEARCH_FETCH_PAGE_COUNT,
)
from backend.core.logger import log
from backend.core.retrieval import trim_search_results
from backend.core.shared_cache_policy import is_shareable_query


# Thread pool for running sync wrappers in isolated event loops
_sync_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sync_tool_")


def _run_async_in_thread(coro):
    """Run an async coroutine in a separate thread with its own event loop."""
    def run_in_new_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    future = _sync_executor.submit(run_in_new_loop)
    return future.result()


async def search_web_tool(
    query: str, time_sensitive: bool = False, shared_cache: bool = True,
    deep: bool = False,
) -> str:
    """
    Search the web for current information.
    Returns formatted answer string with source attribution.

    Args:
        query: Search query string
        time_sensitive: If True, restrict results to the last week for fresher news/current events
        shared_cache: False when the caller opted out of the shared caches
    """
    # The shared caches are an account-less convenience. They are used
    # only when the question cannot identify anyone and the caller has
    # not opted out. Otherwise the search still happens; the question
    # simply stays in the caller's own conversation.
    may_share = shared_cache and is_shareable_query(query)

    # The knowledge base is a long-lived shared cache. It must never answer
    # a question about "now": a week-old entry about a CEO, price or
    # election is worse than no answer. Time-sensitive questions skip it.
    if may_share and not time_sensitive:
        kb_answer = get_knowledge_answer(query)
        if kb_answer:
            answer = kb_answer["answer"]
            source_urls = kb_answer.get("source_urls", [])
            if source_urls:
                sources = ", ".join(source_urls[:3])
                answer = f"{answer}\n\n(Sources: {sources})"
            return f"[knowledge_base] {answer}"

    # Time-sensitive queries get their own bucket and a one-hour lifetime,
    # so "latest news" is never served from yesterday's all-time cache.
    bucket = "fresh" if time_sensitive else ""
    ttl_hours = 1 if time_sensitive else None
    if may_share:
        cached = get_cached_results(query, bucket=bucket, ttl_hours=ttl_hours)
        if cached is not None:
            return await _synthesize_search_answer(
                query,
                cached,
                from_cache=True,
                time_sensitive=time_sensitive,
                may_share=may_share,
                deep=deep,
            )

    # Check quota
    if not quota_available():
        return ("I'd normally search the web for that, but I've hit today's search limit — "
                "this protects the free search plan from running out partway through the month. "
                "Try again tomorrow, or rephrase in case it's something already cached.")

    # Fresh search
    results = search_web(query, time_sensitive=time_sensitive)
    if not results:
        return "I tried to search the web but couldn't get results right now. Web search may not be configured, or the search service is unavailable."

    # Cache results only where sharing is allowed.
    if may_share:
        save_cached_results(query, results, bucket=bucket)
    increment_today_count()

    return await _synthesize_search_answer(
        query,
        results,
        from_cache=False,
        time_sensitive=time_sensitive,
        may_share=may_share,
        deep=deep,
    )


async def _synthesize_search_answer(
    query: str,
    results: list,
    from_cache: bool,
    time_sensitive: bool = False,
    may_share: bool = True,
    deep: bool = False,
) -> str:
    """
    Synthesize answer from search results with verification.
    Simple formatting without AIEngine to avoid recursion.
    """
    # Build a compact answer from only the most useful passages. No result
    # pages are fetched, and the user's question remains after the context.
    results = trim_search_results(results, question=query)
    lines = ["Relevant web search passages:"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}: {r['snippet']} (source: {r['url']})")

    # Optionally read the top result pages and add their extracted text.
    # This is the biggest factual-quality jump for a small model, but it
    # costs network time, so it is off by default (SEARCH_FETCH_PAGES).
    if SEARCH_FETCH_PAGES:
        from backend.core.config import SEARCH_DEEP_PAGE_COUNT
        from backend.core.page_reader import fetch_page

        page_count = SEARCH_DEEP_PAGE_COUNT if deep else SEARCH_FETCH_PAGE_COUNT
        seen = set()
        page_blocks = []
        for r in results[:page_count]:
            url = r.get("url")
            if not url or url in seen:
                continue
            seen.add(url)
            page = await fetch_page(url)
            if not page or not page.get("text"):
                continue
            page_blocks.append(
                f"{page['title']} ({page['url']}):\n{page['text']}"
            )
        if page_blocks:
            lines.append("")
            lines.append("Relevant web page passages:")
            for i, block in enumerate(page_blocks, 1):
                lines.append(f"{i}. {block}")
    lines.append(f"Question: {query}")

    answer = "\n".join(lines)

    # Run verification if enabled
    if VERIFICATION_ENABLED:
        from backend.core.verification import verify_claims
        verification = await verify_claims(answer, query)
        if may_share:
            save_verification_result(query, answer, verification)

        # Save to the shared knowledge base only when the answer is
        # verified, the question is not about "now", and sharing is
        # allowed. A time-sensitive or personal answer must never become
        # a long-lived shared cache entry.
        if (may_share and
            not time_sensitive and
            verification.get("enabled") and
            verification.get("overall_confidence", 0) >= VERIFICATION_MIN_CONFIDENCE and
            verification.get("overall_status") == "verified"):
            source_urls = [r.get("url", "") for r in results if r.get("url")]
            save_knowledge_answer(query, answer, source_urls)

        # Add verification note
        verification_note = format_verification_for_user(verification)
        if verification_note:
            answer += verification_note

    source_tag = "knowledge_base" if (from_cache and not time_sensitive) else "search"
    return f"[{source_tag}] {answer}"


# Synchronous wrapper for non-streaming contexts
def search_web_tool_sync(
    query: str, time_sensitive: bool = False, shared_cache: bool = True,
    deep: bool = False,
) -> str:
    """Sync wrapper for non-streaming contexts. Runs in a separate thread with its own event loop."""
    return _run_async_in_thread(
        search_web_tool(query, time_sensitive, shared_cache, deep=deep)
    )