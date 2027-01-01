"""Deterministic date arithmetic and unit conversion.

The local model is good at prose and unreliable at exact calendar rules and
unit factors. These tests pin the Python helpers, the whole-message routers
(which must never hijack ordinary prose) and the tool registry, including
the sync/async execution fix: native calls to a plain-function tool used to
be awaited and failed.
"""

import asyncio
from datetime import date

import pytest

from backend.core import ai_engine
from backend.tools import (
    TOOL_EXECUTORS,
    TOOL_EXECUTORS_SYNC,
    TOOL_SCHEMAS,
    TOOL_SOURCE_MAP,
    _execute_tool_inner,
    execute_tool,
)
from backend.tools.utility_tool import (
    add_days,
    convert_units,
    date_math_tool,
    days_between,
    days_until,
    parse_date,
    try_conversion_question,
    try_date_question,
    weekday_of,
)

PINNED = date(2026, 11, 21)  # A Saturday, so weekday checks are meaningful.


# ── Date parsing ────────────────────────────────────────────────────────

def test_parse_date_accepts_common_forms():
    assert parse_date("2026-12-25", today=PINNED) == date(2026, 12, 25)
    assert parse_date("25 December 2026", today=PINNED) == date(2026, 12, 25)
    assert parse_date("December 25, 2026", today=PINNED) == date(2026, 12, 25)
    assert parse_date("25th Dec 2026", today=PINNED) == date(2026, 12, 25)
    assert parse_date("today", today=PINNED) == PINNED
    assert parse_date("tomorrow", today=PINNED) == date(2026, 11, 22)
    assert parse_date("yesterday", today=PINNED) == date(2026, 11, 20)


def test_parse_date_without_year_prefers_the_next_occurrence():
    assert parse_date("25 December", today=PINNED) == date(2026, 12, 25)
    assert parse_date("1 March", today=PINNED) == date(2027, 3, 1)


def test_parse_date_rejects_garbage_instead_of_guessing():
    assert parse_date("sometime soon", today=PINNED) is None
    assert parse_date("31 February 2026", today=PINNED) is None
    assert parse_date("", today=PINNED) is None


# ── Date arithmetic ─────────────────────────────────────────────────────

def test_days_until_counts_from_today():
    assert days_until("2026-12-25", now=PINNED) == (
        "34 days until Friday, 25 December 2026."
    )
    assert days_until("2026-11-21", now=PINNED) == (
        "Saturday, 21 November 2026 is today."
    )
    assert "days have passed since" in days_until("2026-11-01", now=PINNED)


def test_days_between_is_order_independent():
    assert days_between("2026-11-21", "2026-12-25", now=PINNED) == (
        "There are 34 days between Saturday, 21 November 2026 and "
        "Friday, 25 December 2026."
    )
    assert days_between("2026-12-25", "2026-11-21", now=PINNED) == (
        "There are 34 days between Saturday, 21 November 2026 and "
        "Friday, 25 December 2026."
    )


def test_add_days_works_in_both_directions():
    assert add_days(10, now=PINNED) == (
        "10 days after Saturday, 21 November 2026 is "
        "Tuesday, 01 December 2026."
    )
    assert add_days(-21, now=PINNED) == (
        "21 days before Saturday, 21 November 2026 is "
        "Saturday, 31 October 2026."
    )
    assert add_days(3, base="2026-12-30", now=PINNED) == (
        "3 days after Wednesday, 30 December 2026 is Saturday, 02 January 2027."
    )


def test_weekday_of_names_the_day():
    assert weekday_of("2026-12-25", now=PINNED) == (
        "Friday, 25 December 2026 is a Friday."
    )
    assert weekday_of("nonsense", now=PINNED) is None


# ── Unit conversion ─────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "value, source, target, expected",
    [
        (5, "miles", "km", "5 mi = 8.04672 km"),
        (12, "kg", "pounds", "12 kg = 26.4555 lb"),
        (1, "gb", "mb", "1 GB = 1024 MB"),
        (100, "C", "F", "100 °C = 212 °F"),
        (32, "fahrenheit", "celsius", "32 °F = 0 °C"),
        (1, "hour", "minutes", None),  # time is not in the table
    ],
)
def test_convert_units(value, source, target, expected):
    assert convert_units(value, source, target) == expected


def test_convert_units_explains_mismatched_dimensions():
    answer = convert_units(5, "kg", "km")
    assert "different things" in answer
    answer = convert_units(5, "kg", "celsius")
    assert "temperature" in answer


def test_unknown_units_return_none_so_the_router_can_fall_through():
    assert convert_units(5, "apples", "km") is None
    assert convert_units("many", "km", "mi") is None


# ── Whole-message routers ───────────────────────────────────────────────

def test_date_router_answers_exact_questions_only():
    assert try_date_question("how many days until 25 December 2026", now=PINNED)
    assert try_date_question("what date is it in 30 days", now=PINNED)
    assert try_date_question("what date was it 10 days ago", now=PINNED)
    assert try_date_question(
        "what day of the week is 25 December 2026", now=PINNED
    )

    # Ordinary prose that merely mentions the words must not be hijacked.
    assert try_date_question(
        "I need to write an essay about how many days until the deadline",
        now=PINNED,
    ) is None
    assert try_date_question("the date on the document was unclear", now=PINNED) is None
    assert try_date_question("how many days until the cows come home", now=PINNED) is None


def test_conversion_router_requires_both_units():
    assert try_conversion_question("convert 5 miles to km") == "5 mi = 8.04672 km"
    assert try_conversion_question("5 miles to km") == "5 mi = 8.04672 km"
    assert try_conversion_question("how many pounds is 12 kg") == "12 kg = 26.4555 lb"

    assert try_conversion_question("I ran 5 miles in an hour") is None
    assert try_conversion_question("convert 5 apples to km") is None
    assert try_conversion_question("put 5 apples in the bag") is None


def test_engine_routes_exact_questions_without_a_model():
    engine = ai_engine.AIEngine()
    context = {}
    answer = engine._direct_tool_answer(
        "how many days until 25 December 2026", context
    )
    assert "25 December 2026" in answer
    assert "date_math" in context.get("_tools_used", [])

    answer = engine._direct_tool_answer("convert 5 miles to km", {})
    assert answer == "5 mi = 8.04672 km"

    # Prose is left to the model.
    assert engine._direct_tool_answer(
        "I might convert my garage into an office next year", {}
    ) is None


# ── Tool registry and execution ─────────────────────────────────────────

def test_registry_contains_the_new_tools_everywhere():
    names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
    assert {"date_math", "convert_units"} <= names
    for name in ("date_math", "convert_units"):
        assert name in TOOL_EXECUTORS
        assert name in TOOL_EXECUTORS_SYNC
        assert TOOL_SOURCE_MAP[name] == "chat"


def test_sync_tools_execute_inside_the_async_executor():
    """The old code awaited a plain return value and every sync tool failed."""
    assert asyncio.run(
        _execute_tool_inner("calculate", {"expression": "17*24"})
    ) == "17*24 = 408"

    assert asyncio.run(
        _execute_tool_inner("date_math", {"operation": "weekday", "date": "2026-12-25"})
    ) == "Friday, 25 December 2026 is a Friday."

    assert asyncio.run(
        _execute_tool_inner(
            "convert_units",
            {"value": 5, "from_unit": "miles", "to_unit": "km"},
        )
    ) == "5 mi = 8.04672 km"


def test_non_external_tools_do_not_claim_a_source():
    context = {}
    result = asyncio.run(
        execute_tool(
            "convert_units",
            {"value": 12, "from_unit": "kg", "to_unit": "pounds"},
            context,
        )
    )
    assert result == "12 kg = 26.4555 lb"
    assert "_sources" not in context


def test_date_math_tool_reports_bad_input_plainly():
    assert "couldn't read that date" in date_math_tool("days_until", "soon")
    assert "whole number of days" in date_math_tool("add_days", "", "", "later")
    assert "Unknown date operation" in date_math_tool("phase_of_moon")
