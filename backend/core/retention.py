"""Bounded retention cleanup for data that is not tied to one account.

The audit log and account content have their own retention paths. This
module handles the three shared caches that web search and fact checking
produce. They are deliberately shared (so one user's search can help the
next), which means they have no username to delete when an account goes
away. The honest answer is a short, documented retention window:

  search_cache           raw results           SEARCH_CACHE_HOURS (24h)
  knowledge_base         synthesized answers   KNOWLEDGE_BASE_RETENTION_DAYS (7)
  verification_results   claim checks          VERIFICATION_RETENTION_DAYS (90)

Per-account daily quota rows are pruned too (MESSAGE_USAGE_RETENTION_DAYS,
35 days), on top of being deleted immediately with the account.

Operational logs are bounded here as well. `watchdog.log` grows by one
line every five minutes forever; it contains no chat text, but it should
not grow without limit on a laptop. When it passes 1 MB, the oldest lines
are dropped and the newest 2,000 are kept.

A retention value of 0 disables that individual database prune. The daily
"Cybertob Token Cleanup" task calls run_retention_cleanup(); the queries
are indexed/small enough to run in one pass.
"""

import os
from datetime import datetime, timedelta, timezone

from backend.core.config import (
    KNOWLEDGE_BASE_RETENTION_DAYS,
    LOG_TOTAL_MAX_MB,
    MESSAGE_USAGE_RETENTION_DAYS,
    SEARCH_CACHE_HOURS,
    VERIFICATION_RETENTION_DAYS,
)
from backend.core.db import get_connection

_PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
_WATCHDOG_LOG_PATH = os.path.join(
    _PROJECT_ROOT, "backend", "data", "watchdog.log"
)
_WATCHDOG_LOG_MAX_BYTES = 1024 * 1024
_WATCHDOG_LOG_KEEP_LINES = 2000


def _now(now=None):
    return now or datetime.now(timezone.utc)


def _prune(sql: str, cutoff: str) -> int:
    conn = get_connection()
    try:
        cursor = conn.execute(sql, (cutoff,))
        conn.commit()
        return max(0, cursor.rowcount)
    finally:
        conn.close()


def cleanup_expired_search_cache(hours=None, now=None) -> int:
    """Delete raw search results older than the cache validity window."""
    if hours is None:
        hours = SEARCH_CACHE_HOURS
    if hours <= 0:
        return 0
    cutoff = (_now(now) - timedelta(hours=hours)).isoformat()
    return _prune(
        "DELETE FROM search_cache WHERE julianday(created_at) < julianday(?)",
        cutoff,
    )


def cleanup_knowledge_base(days=None, now=None) -> int:
    """Delete synthesized answers that have been shared for too long."""
    if days is None:
        days = KNOWLEDGE_BASE_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = (_now(now) - timedelta(days=days)).isoformat()
    return _prune(
        "DELETE FROM knowledge_base WHERE julianday(created_at) < julianday(?)",
        cutoff,
    )


def cleanup_verification_results(days=None, now=None) -> int:
    """Delete old claim-verification records (they repeat query text)."""
    if days is None:
        days = VERIFICATION_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = (_now(now) - timedelta(days=days)).isoformat()
    return _prune(
        "DELETE FROM verification_results WHERE julianday(created_at) < julianday(?)",
        cutoff,
    )


def cleanup_message_usage(days=None, now=None) -> int:
    """Delete daily quota rows older than the retention window."""
    if days is None:
        days = MESSAGE_USAGE_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = (_now(now) - timedelta(days=days)).date().isoformat()
    return _prune(
        "DELETE FROM message_usage WHERE usage_date < ?",
        cutoff,
    )


def cleanup_watchdog_log(
    path=None,
    max_bytes=_WATCHDOG_LOG_MAX_BYTES,
    keep_lines=_WATCHDOG_LOG_KEEP_LINES,
) -> int:
    """Keep the watchdog log bounded, returning the number of dropped lines.

    The watchdog appends one line every five minutes. Rotating in place is
    safe because the script only holds the file open for the duration of a
    single append. If Windows has the file locked for a moment, this is a
    no-op rather than a cleanup failure: the next daily run will try again.
    """
    path = path or _WATCHDOG_LOG_PATH
    temp_path = path + ".tmp"
    try:
        if not os.path.exists(path) or os.path.getsize(path) <= max_bytes:
            return 0
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
        if len(lines) <= keep_lines:
            return 0
        with open(temp_path, "w", encoding="utf-8") as handle:
            handle.writelines(lines[-keep_lines:])
        os.replace(temp_path, path)
        return len(lines) - keep_lines
    except OSError:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        return 0


def cleanup_log_files(total_max_mb=None) -> int:
    """Keep application/watchdog logs within a shared size budget.

    Rotated application-log backups are removed oldest first. If the active
    files still exceed the budget, their oldest bytes are trimmed in place.
    The operation never logs file contents and tolerates a temporarily locked
    Windows file, leaving it for the next daily run.
    """
    value = LOG_TOTAL_MAX_MB if total_max_mb is None else total_max_mb
    budget = int(value * 1024 * 1024)
    if budget <= 0:
        return 0
    data_dir = os.path.join(_PROJECT_ROOT, "backend", "data")
    candidates = []
    for name in (
        "cybertob.log.3",
        "cybertob.log.2",
        "cybertob.log.1",
        "watchdog_err.log",
        "watchdog_out.log",
        "watchdog.log",
        "cybertob.log",
    ):
        path = os.path.join(data_dir, name)
        if os.path.isfile(path):
            candidates.append(path)

    def total_size():
        return sum(os.path.getsize(path) for path in candidates if os.path.isfile(path))

    removed = 0
    # Old rotations are disposable and usually not held open by the server.
    for path in list(candidates):
        excess = total_size() - budget
        if excess <= 0:
            return removed
        if not os.path.basename(path).startswith("cybertob.log."):
            continue
        try:
            size = os.path.getsize(path)
            os.remove(path)
            candidates.remove(path)
            removed += size
        except OSError:
            continue

    # Oldest active logs are trimmed first, preserving each file's newest
    # bytes. Start the kept tail on a newline so the next line stays readable.
    for path in candidates:
        excess = total_size() - budget
        if excess <= 0:
            break
        try:
            size = os.path.getsize(path)
            drop = min(size, excess)
            if drop <= 0:
                continue
            with open(path, "r+b") as handle:
                handle.seek(drop)
                tail = handle.read()
            newline = tail.find(b"\n")
            if 0 <= newline < len(tail) - 1:
                tail = tail[newline + 1:]
            with open(path, "r+b") as handle:
                handle.seek(0)
                handle.write(tail)
                handle.truncate()
            removed += size - len(tail)
        except OSError:
            continue
    return removed


def run_retention_cleanup() -> dict:
    """Run every shared-cache prune and return the deleted row/line counts."""
    return {
        "search_cache": cleanup_expired_search_cache(),
        "knowledge_base": cleanup_knowledge_base(),
        "verification_results": cleanup_verification_results(),
        "message_usage": cleanup_message_usage(),
        "watchdog_log": cleanup_watchdog_log(),
        "log_bytes": cleanup_log_files(),
    }
