# 🧠 SEARCH QUOTA TRACKER
#
# SearXNG is self-hosted, but we still cap daily searches to prevent
# excessive load on the instance. Cache hits don't count against the
# limit. This tracks how many REAL searches happened today and refuses
# new ones past a daily limit, so one bad day can't overload the instance.

from datetime import date

from backend.core.db import get_connection
from backend.core.config import SEARCH_DAILY_LIMIT


def _today() -> str:
    return date.today().isoformat()


def quota_available() -> bool:
    """True if today's search count is still under the daily limit."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM search_usage WHERE date = ?", (_today(),))
    row = cursor.fetchone()
    conn.close()

    used = row[0] if row else 0
    return used < SEARCH_DAILY_LIMIT


def increment_today_count():
    """Call this ONLY after an actual SearXNG search — never for cache hits."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO search_usage (date, count) VALUES (?, 1)
        ON CONFLICT(date) DO UPDATE SET count = count + 1
        """,
        (_today(),),
    )
    conn.commit()
    conn.close()


def get_today_count() -> int:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT count FROM search_usage WHERE date = ?", (_today(),))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else 0