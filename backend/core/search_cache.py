# 🧠 SEARCH RESULT CACHE
#
# This is the "if two users ask the same thing, only search once" logic.
# Cached per NORMALIZED query text (lowercased, extra whitespace
# collapsed) so "Greek passport requirements" and "greek passport
# requirements " hit the same cache entry. This is shared across ALL
# users — search_cache isn't tied to any one username, since the whole
# point is other users benefiting from a search someone already ran.

import json
from datetime import datetime, timedelta, timezone

from backend.core.db import get_connection
from backend.core.config import SEARCH_CACHE_HOURS


def _normalize(query: str) -> str:
    return " ".join(query.strip().lower().split())


def _cache_key(query: str, bucket: str = "") -> str:
    normalized = _normalize(query)
    return f"{normalized}|{bucket}" if bucket else normalized


def get_cached_results(query: str, bucket: str = "", ttl_hours: int = None):
    """Returns cached results if they exist and haven't expired, else None.

    `bucket` separates answers that must never be reused across freshness
    modes: a time-sensitive search uses its own bucket, so "latest news"
    cannot be served from an all-time entry. `ttl_hours` shortens the
    lifetime for that bucket.
    """
    normalized = _cache_key(query, bucket)
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT results_json, created_at FROM search_cache WHERE query_normalized = ?",
        (normalized,),
    )
    row = cursor.fetchone()
    conn.close()

    if not row:
        return None

    results_json, created_at = row
    created = datetime.fromisoformat(created_at)
    if created.tzinfo is None:
        # SQLite's datetime('now') stores naive UTC timestamps.
        created = created.replace(tzinfo=timezone.utc)

    max_age = SEARCH_CACHE_HOURS if ttl_hours is None else ttl_hours
    if datetime.now(timezone.utc) - created > timedelta(hours=max_age):
        return None  # expired — treat as a cache miss

    return json.loads(results_json)


def save_cached_results(query: str, results, bucket: str = ""):
    normalized = _cache_key(query, bucket)
    conn = get_connection()
    cursor = conn.cursor()
    # Replace any existing entry for this query rather than accumulating
    # duplicates — we always want the most recent search's results.
    cursor.execute(
        "DELETE FROM search_cache WHERE query_normalized = ?", (normalized,)
    )
    cursor.execute(
        "INSERT INTO search_cache (query_normalized, results_json) VALUES (?, ?)",
        (normalized, json.dumps(results)),
    )
    conn.commit()
    conn.close()