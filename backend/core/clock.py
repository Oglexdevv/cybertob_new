"""Current date and time context for the local model.

A small local model has no reliable sense of "today": it answers date
questions from its training data, which is why older assistants confidently
name last year. Supplying the machine's own clock as a system message is
deterministic, costs almost nothing, and lets every relative-date question
("today", "this week", "how many days until...") be answered without a web
search.

The helper takes an optional `now` so tests can pin the clock without
touching the machine time.
"""

from datetime import datetime


def current_datetime(now=None) -> datetime:
    """Return the machine's local, timezone-aware time (or `now`)."""
    if now is not None:
        return now
    return datetime.now().astimezone()


def clock_context(now=None) -> str:
    """A one-line system message describing the current local time.

    It is deliberately short and neutral; the model is told not to mention
    the note unless the question actually depends on the current time.
    """
    current = current_datetime(now)
    zone = current.strftime("%Z") or "local time"
    offset = current.strftime("%z")
    offset_label = f"UTC{offset[:3]}:{offset[3:]}" if offset else "local offset"
    return (
        "Current date and time on this machine: "
        f"{current.strftime('%A, %d %B %Y, %H:%M')} "
        f"({zone}, {offset_label}). "
        "Use it for questions about today, now, or relative dates. "
        "Do not mention this note unless it is relevant."
    )
