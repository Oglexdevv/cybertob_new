"""Daily chat quotas for a shared, single-GPU deployment.

Cybertob runs on one RTX 4050 and answers every user through one
sequential queue. Without a cap, two or three heavy users could consume
the machine all day and make the beta unusable for everyone else.

There are two independent limits:

* USER_DAILY_MESSAGE_LIMIT   — how many messages one account may send
                               per *local* day (default 40).
* GLOBAL_DAILY_MESSAGE_LIMIT — how many messages the whole instance may
                               answer per UTC day (default 300).

The per-user day follows the browser's clock. A beta user in Nicosia and
a user in Athens should both see "today" reset at their own midnight, not
at 02:00 or 03:00 because the server happens to run in UTC. The browser
sends its UTC offset in minutes with every request; the server validates
it to the real-world range (-14h..+14h) and stores the counter under the
resulting local date. A missing or bogus offset falls back to UTC.

The instance-wide counter deliberately stays on UTC. It protects one
laptop from the whole beta, and a cap that rolls over at different
moments for different people would let the machine exceed its real daily
budget. It lives in the same table under the reserved username
``__instance__``, so a reservation is still one atomic transaction.

A value of 0 disables that limit. Counts are claimed with BEGIN
IMMEDIATE, so two concurrent requests cannot both slip past the last
remaining slot.

The quota is charged when a request is accepted into the queue. If the
enqueue itself fails, the chat route calls release_message() to give the
slot back. A request that was processed but produced an error still
counts: it consumed the GPU's time.
"""

from datetime import datetime, timedelta, timezone

from backend.core.config import (
    GLOBAL_DAILY_MESSAGE_LIMIT,
    USER_DAILY_MESSAGE_LIMIT,
)
from backend.core.db import get_connection

# The reserved username that holds the instance-wide UTC counter. It can
# never collide with a real account: usernames are validated separately and
# this one is not a valid signup name.
INSTANCE_COUNTER_USERNAME = "__instance__"

# Real-world UTC offsets run from UTC-12 to UTC+14. -14..+14 is a safe
# superset and rejects nonsense such as 999999 without discarding a valid
# offset from a browser that reports one we did not expect.
MAX_UTC_OFFSET_MINUTES = 14 * 60
MIN_UTC_OFFSET_MINUTES = -14 * 60


def normalize_utc_offset(value) -> int:
    """Clamp a browser-supplied UTC offset to the real-world range.

    Accepts an int, a numeric string, or None. Anything unparseable means
    "unknown", which safely behaves like UTC instead of failing a chat.
    """
    if value is None or value == "":
        return 0
    try:
        minutes = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(MIN_UTC_OFFSET_MINUTES, min(MAX_UTC_OFFSET_MINUTES, minutes))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _today_utc() -> str:
    return _utc_now().date().isoformat()


def today_for_offset(utc_offset_minutes: int = 0) -> str:
    """The quota day a browser at this offset is currently in."""
    offset = normalize_utc_offset(utc_offset_minutes)
    return (_utc_now() + timedelta(minutes=offset)).date().isoformat()


def _reset_info(utc_offset_minutes: int = 0):
    """Return (reset_at_iso, seconds) for the next local midnight.

    reset_at is timezone-aware so the browser can format it without
    guessing. The seconds value is computed from the same instant, so a
    Retry-After header can never point past the reset or sit at zero.
    """
    offset = normalize_utc_offset(utc_offset_minutes)
    tz = timezone(timedelta(minutes=offset))
    local_now = _utc_now().astimezone(tz)
    reset_at = (local_now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return reset_at.isoformat(), max(1, int((reset_at - local_now).total_seconds()))


def _read_user_count(cursor, username: str, day: str) -> int:
    cursor.execute(
        "SELECT count FROM message_usage WHERE usage_date = ? AND username = ?",
        (day, username),
    )
    row = cursor.fetchone()
    return int(row[0]) if row else 0


def _has_instance_counter(cursor) -> bool:
    cursor.execute(
        "SELECT 1 FROM message_usage WHERE username = ? LIMIT 1",
        (INSTANCE_COUNTER_USERNAME,),
    )
    return cursor.fetchone() is not None


def _read_global_count(cursor, utc_day: str) -> int:
    """Read the instance-wide UTC counter for a day.

    The counter is a reserved row. On the very first run after this
    feature shipped there is no reserved row yet, so the existing
    per-user rows for the day seed it. Once any reserved row exists, a
    missing row for a new day means zero: a user's local date may equal
    the new UTC date while their earlier messages were already counted
    under the previous UTC day, and re-reading those rows would count
    them twice.
    """
    cursor.execute(
        "SELECT count FROM message_usage WHERE usage_date = ? AND username = ?",
        (utc_day, INSTANCE_COUNTER_USERNAME),
    )
    row = cursor.fetchone()
    if row is not None:
        return int(row[0])

    if _has_instance_counter(cursor):
        return 0

    cursor.execute(
        "SELECT COALESCE(SUM(count), 0) FROM message_usage "
        "WHERE usage_date = ? AND username != ?",
        (utc_day, INSTANCE_COUNTER_USERNAME),
    )
    return int(cursor.fetchone()[0] or 0)


def instance_messages_today() -> int:
    """Messages the whole instance answered in the current UTC day."""
    conn = get_connection()
    try:
        return _read_global_count(conn.cursor(), _today_utc())
    finally:
        conn.close()


def _format(day: str, used: int, global_used: int, utc_offset_minutes: int) -> dict:
    reset_at, reset_after = _reset_info(utc_offset_minutes)
    limit = USER_DAILY_MESSAGE_LIMIT
    global_limit = GLOBAL_DAILY_MESSAGE_LIMIT

    return {
        "date": day,
        "utc_offset_minutes": normalize_utc_offset(utc_offset_minutes),
        "used": used,
        "limit": limit,
        "remaining": max(0, limit - used) if limit > 0 else None,
        "global_used": global_used,
        "global_limit": global_limit,
        "global_remaining": (
            max(0, global_limit - global_used) if global_limit > 0 else None
        ),
        "reset_at": reset_at,
        "reset_after_seconds": reset_after,
        "blocked_by": None,
    }


def get_message_usage(username: str, utc_offset_minutes: int = 0) -> dict:
    """Read-only snapshot of the caller's current quota day."""
    day = today_for_offset(utc_offset_minutes)
    conn = get_connection()
    try:
        cursor = conn.cursor()
        used = _read_user_count(cursor, username, day)
        global_used = _read_global_count(cursor, _today_utc())
    finally:
        conn.close()
    return _format(day, used, global_used, utc_offset_minutes)


def reserve_message(username: str, utc_offset_minutes: int = 0):
    """Atomically claim one message slot.

    Returns (allowed, usage). When allowed is False, usage["blocked_by"]
    is "user" or "global" so the route can explain which limit was hit.
    """
    day = today_for_offset(utc_offset_minutes)
    utc_day = _today_utc()
    limit = USER_DAILY_MESSAGE_LIMIT
    global_limit = GLOBAL_DAILY_MESSAGE_LIMIT

    conn = get_connection()
    try:
        # Take the write lock before reading, otherwise two requests can
        # both see the last free slot and both increment past the cap.
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        used = _read_user_count(cursor, username, day)
        global_used = _read_global_count(cursor, utc_day)

        if limit > 0 and used >= limit:
            conn.rollback()
            usage = _format(day, used, global_used, utc_offset_minutes)
            usage["blocked_by"] = "user"
            return False, usage

        if global_limit > 0 and global_used >= global_limit:
            conn.rollback()
            usage = _format(day, used, global_used, utc_offset_minutes)
            usage["blocked_by"] = "global"
            return False, usage

        cursor.execute(
            """
            INSERT INTO message_usage (usage_date, username, count)
            VALUES (?, ?, 1)
            ON CONFLICT (usage_date, username)
            DO UPDATE SET count = count + 1
            """,
            (day, username),
        )
        cursor.execute(
            """
            INSERT INTO message_usage (usage_date, username, count)
            VALUES (?, ?, 1)
            ON CONFLICT (usage_date, username)
            DO UPDATE SET count = count + 1
            """,
            (utc_day, INSTANCE_COUNTER_USERNAME),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return True, _format(day, used + 1, global_used + 1, utc_offset_minutes)


def release_message(username: str, utc_offset_minutes: int = 0) -> None:
    """Give a reserved slot back (used when the request never enqueued)."""
    day = today_for_offset(utc_offset_minutes)
    utc_day = _today_utc()
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        for usage_day, usage_name in (
            (day, username),
            (utc_day, INSTANCE_COUNTER_USERNAME),
        ):
            cursor.execute(
                """
                UPDATE message_usage
                SET count = count - 1
                WHERE usage_date = ? AND username = ? AND count > 0
                """,
                (usage_day, usage_name),
            )
            cursor.execute(
                """
                DELETE FROM message_usage
                WHERE usage_date = ? AND username = ? AND count <= 0
                """,
                (usage_day, usage_name),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
