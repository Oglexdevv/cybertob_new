"""Deterministic date arithmetic and unit conversion.

The local model is fluent but unreliable at exact calendar rules and unit
factors. These helpers are plain Python, work offline, and are used both by
native tool calling and by whole-message routes in AIEngine.

Every route is anchored on the whole message. A sentence that merely
mentions a date or a unit is not hijacked: both units must be recognised and
both dates must parse before anything is answered here.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

# ── Date parsing ────────────────────────────────────────────────────────

_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_DMY_RE = re.compile(
    rf"^(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_PATTERN})(?:\s+(\d{{4}}))?$",
    re.IGNORECASE,
)
_MDY_RE = re.compile(
    rf"^({_MONTH_PATTERN})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?$",
    re.IGNORECASE,
)
_DATE_WORDS = {"today": 0, "tomorrow": 1, "yesterday": -1}


def _today(now=None) -> date:
    """The local date, or a caller-supplied date for tests."""
    if now is None:
        return datetime.now().date()
    if isinstance(now, datetime):
        return now.date()
    if isinstance(now, date):
        return now
    raise TypeError("now must be a date or datetime")


def parse_date(text: str, today=None, prefer_future: bool = True):
    """Parse a date written as ISO, '25 December 2026' or 'December 25, 2026'.

    A date without a year means the next occurrence when `prefer_future` is
    true (the natural reading of "days until 25 December"), otherwise the
    current year. Returns None rather than guessing at an ambiguous string.
    """
    base = _today(today)
    value = " ".join(str(text or "").strip().lower().split())
    value = re.sub(r"^(?:the\s+)", "", value)
    value = value.strip(" ?!.,;")

    if value in _DATE_WORDS:
        return base + timedelta(days=_DATE_WORDS[value])

    match = _ISO_RE.match(value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            return None

    match = _DMY_RE.match(value)
    if match:
        day = int(match.group(1))
        month = _MONTHS[match.group(2).lower()]
        year = int(match.group(3)) if match.group(3) else base.year
        candidate = _safe_date(year, month, day)
        if candidate is None:
            return None
        if not match.group(3) and prefer_future and candidate < base:
            candidate = _safe_date(year + 1, month, day)
        return candidate

    match = _MDY_RE.match(value)
    if match:
        month = _MONTHS[match.group(1).lower()]
        day = int(match.group(2))
        year = int(match.group(3)) if match.group(3) else base.year
        candidate = _safe_date(year, month, day)
        if candidate is None:
            return None
        if not match.group(3) and prefer_future and candidate < base:
            candidate = _safe_date(year + 1, month, day)
        return candidate

    return None


def _safe_date(year: int, month: int, day: int):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _label(value: date) -> str:
    return value.strftime("%A, %d %B %Y")


# ── Date arithmetic ─────────────────────────────────────────────────────


def days_until(target: str, now=None):
    """Days from today until a date, or None when the date cannot be read."""
    base = _today(now)
    parsed = parse_date(target, today=base)
    if parsed is None:
        return None
    delta = (parsed - base).days
    if delta == 0:
        return f"{_label(parsed)} is today."
    if delta > 0:
        return f"{delta} days until {_label(parsed)}."
    return f"{abs(delta)} days have passed since {_label(parsed)}."


def days_between(first: str, second: str, now=None):
    """The absolute number of days between two readable dates, or None."""
    base = _today(now)
    start = parse_date(first, today=base, prefer_future=False)
    end = parse_date(second, today=base, prefer_future=False)
    if start is None or end is None:
        return None
    if end < start:
        start, end = end, start
    return (
        f"There are {(end - start).days} days between "
        f"{_label(start)} and {_label(end)}."
    )


def add_days(days: int, base: str = "", now=None):
    """The date `days` after a base date (today when omitted)."""
    today = _today(now)
    start = today
    if base:
        parsed = parse_date(base, today=today, prefer_future=False)
        if parsed is None:
            return None
        start = parsed
    try:
        amount = int(days)
    except (TypeError, ValueError):
        return None
    result = start + timedelta(days=amount)
    direction = "after" if amount >= 0 else "before"
    return (
        f"{abs(amount)} days {direction} {_label(start)} is "
        f"{_label(result)}."
    )


def weekday_of(target: str, now=None):
    """The weekday of a readable date, or None."""
    parsed = parse_date(target, today=_today(now))
    if parsed is None:
        return None
    return f"{_label(parsed)} is a {parsed.strftime('%A')}."


# ── Unit conversion ─────────────────────────────────────────────────────

# Each entry is (dimension, factor to the dimension's base unit, display).
# Length uses metres, mass kilograms, volume litres, speed metres/second and
# data bytes. Temperature is handled separately because it is not a ratio.
_UNITS = {
    "mm": ("length", 0.001, "mm"),
    "cm": ("length", 0.01, "cm"),
    "m": ("length", 1.0, "m"),
    "km": ("length", 1000.0, "km"),
    "in": ("length", 0.0254, "in"),
    "ft": ("length", 0.3048, "ft"),
    "yd": ("length", 0.9144, "yd"),
    "mi": ("length", 1609.344, "mi"),
    "nmi": ("length", 1852.0, "nmi"),
    "mg": ("mass", 1e-6, "mg"),
    "g": ("mass", 0.001, "g"),
    "kg": ("mass", 1.0, "kg"),
    "t": ("mass", 1000.0, "t"),
    "oz": ("mass", 0.028349523125, "oz"),
    "lb": ("mass", 0.45359237, "lb"),
    "st": ("mass", 6.35029318, "st"),
    "ml": ("volume", 0.001, "ml"),
    "l": ("volume", 1.0, "l"),
    "tsp": ("volume", 0.00492892159375, "tsp"),
    "tbsp": ("volume", 0.01478676478125, "tbsp"),
    "cup": ("volume", 0.2365882365, "cup"),
    "pt": ("volume", 0.473176473, "pt"),
    "qt": ("volume", 0.946352946, "qt"),
    "gal": ("volume", 3.785411784, "gal"),
    "mps": ("speed", 1.0, "m/s"),
    "kmh": ("speed", 0.2777777777777778, "km/h"),
    "mph": ("speed", 0.44704, "mph"),
    "knot": ("speed", 0.5144444444444445, "kn"),
    "b": ("data", 1.0, "B"),
    "kb": ("data", 1024.0, "KB"),
    "mb": ("data", 1048576.0, "MB"),
    "gb": ("data", 1073741824.0, "GB"),
    "tb": ("data", 1099511627776.0, "TB"),
}

_TEMPERATURES = {"c": "C", "f": "F", "k": "K"}

_ALIASES = {
    # length
    "millimetre": "mm", "millimeter": "mm", "millimetres": "mm", "millimeters": "mm",
    "centimetre": "cm", "centimeter": "cm", "centimetres": "cm", "centimeters": "cm",
    "metre": "m", "meter": "m", "metres": "m", "meters": "m",
    "kilometre": "km", "kilometer": "km", "kilometres": "km", "kilometers": "km",
    "inch": "in", "inches": "in",
    "foot": "ft", "feet": "ft",
    "yard": "yd", "yards": "yd",
    "mile": "mi", "miles": "mi",
    "nauticalmile": "nmi", "nauticalmiles": "nmi", "nm": "nmi",
    # mass
    "milligram": "mg", "milligrams": "mg",
    "gram": "g", "grams": "g",
    "kilogram": "kg", "kilograms": "kg", "kilo": "kg", "kilos": "kg",
    "tonne": "t", "tonnes": "t", "metricton": "t", "metrictons": "t",
    "ounce": "oz", "ounces": "oz",
    "pound": "lb", "pounds": "lb", "lbs": "lb",
    "stone": "st", "stones": "st",
    # volume
    "millilitre": "ml", "milliliter": "ml", "millilitres": "ml", "milliliters": "ml",
    "litre": "l", "liter": "l", "litres": "l", "liters": "l",
    "teaspoon": "tsp", "teaspoons": "tsp",
    "tablespoon": "tbsp", "tablespoons": "tbsp",
    "cups": "cup",
    "pint": "pt", "pints": "pt",
    "quart": "qt", "quarts": "qt",
    "gallon": "gal", "gallons": "gal",
    # speed
    "metrespersecond": "mps", "meterspersecond": "mps", "m/s": "mps",
    "kilometresperhour": "kmh", "kilometersperhour": "kmh",
    "kmperhour": "kmh", "kph": "kmh", "km/h": "kmh",
    "milesperhour": "mph", "mileperhour": "mph",
    "knots": "knot", "kn": "knot",
    # data
    "byte": "b", "bytes": "b",
    "kilobyte": "kb", "kilobytes": "kb",
    "megabyte": "mb", "megabytes": "mb",
    "gigabyte": "gb", "gigabytes": "gb",
    "terabyte": "tb", "terabytes": "tb",
    # temperature
    "celsius": "c", "centigrade": "c",
    "fahrenheit": "f",
    "kelvin": "k",
}


def _normalize_unit(unit: str):
    value = str(unit or "").strip().lower()
    value = value.replace("°", "").replace("º", "")
    value = re.sub(r"\s+", "", value)
    value = value.rstrip(".")
    if value in _TEMPERATURES:
        return value
    if value in _UNITS:
        return value
    return _ALIASES.get(value)


def is_unit(unit: str) -> bool:
    return _normalize_unit(unit) is not None


def _number(value):
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _to_celsius(value: float, unit: str) -> float:
    if unit == "c":
        return value
    if unit == "f":
        return (value - 32.0) * 5.0 / 9.0
    return value - 273.15


def _from_celsius(value: float, unit: str) -> float:
    if unit == "c":
        return value
    if unit == "f":
        return value * 9.0 / 5.0 + 32.0
    return value + 273.15


def convert_units(value, from_unit: str, to_unit: str):
    """Convert a number between compatible units, or explain why not.

    Returns None only when a unit is unrecognised, so the whole-message
    router can fall through to the model instead of hijacking the sentence.
    """
    number = _number(value)
    source = _normalize_unit(from_unit)
    target = _normalize_unit(to_unit)
    if number is None or source is None or target is None:
        return None

    if source in _TEMPERATURES or target in _TEMPERATURES:
        if source not in _TEMPERATURES or target not in _TEMPERATURES:
            return (
                f"I can't convert {from_unit.strip()} to {to_unit.strip()} — "
                "one is a temperature and the other is not."
            )
        result = _from_celsius(_to_celsius(number, source), target)
        return (
            f"{number:g} °{_TEMPERATURES[source]} = "
            f"{result:.6g} °{_TEMPERATURES[target]}"
        )

    source_info = _UNITS[source]
    target_info = _UNITS[target]
    if source_info[0] != target_info[0]:
        return (
            f"I can't convert {from_unit.strip()} to {to_unit.strip()} — "
            "they measure different things."
        )

    result = number * source_info[1] / target_info[1]
    return f"{number:g} {source_info[2]} = {result:.6g} {target_info[2]}"


# ── Whole-message routes ────────────────────────────────────────────────


def try_date_question(message: str, now=None):
    """Answer an unambiguous date-arithmetic question, or return None."""
    text = " ".join((message or "").strip().split())
    lowered = text.lower()

    match = re.match(r"^how many days (?:until|to|till) (.+?)\s*[?!.]*$", text, re.I)
    if match:
        return days_until(match.group(1), now=now)

    match = re.match(
        r"^how many days (?:are there )?between (.+?) and (.+?)\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return days_between(match.group(1), match.group(2), now=now)

    match = re.match(
        r"^what(?:'s| is) the date (?:in|after) (\d+) days?\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return add_days(int(match.group(1)), now=now)

    match = re.match(
        r"^what date (?:is it |will it be )?in (\d+) days?\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return add_days(int(match.group(1)), now=now)

    match = re.match(
        r"^what date was it (\d+) days? ago\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return add_days(-int(match.group(1)), now=now)

    match = re.match(
        r"^what(?:'s| is) the date (\d+) days? (?:after|from) (.+?)\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return add_days(int(match.group(1)), base=match.group(2), now=now)

    match = re.match(
        r"^what day of the week (?:is|was|will be) (.+?)\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return weekday_of(match.group(1), now=now)

    match = re.match(
        r"^what weekday (?:is|was|will be) (.+?)\s*[?!.]*$",
        text,
        re.I,
    )
    if match:
        return weekday_of(match.group(1), now=now)

    # Avoid an unused-variable warning while keeping the normalised text
    # available for future anchored patterns.
    _ = lowered
    return None


_CONVERSION_RE = re.compile(
    r"^(?:convert\s+)?(?P<value>-?\d+(?:\.\d+)?)\s*"
    r"(?P<from>[a-zA-Z°/ ]+?)\s+(?:to|into|in)\s+"
    r"(?P<to>[a-zA-Z°/ ]+?)\s*[?!.]*$",
    re.IGNORECASE,
)
_HOW_MANY_RE = re.compile(
    r"^how many (?P<to>[a-zA-Z°/ ]+?) (?:is|are) "
    r"(?P<value>-?\d+(?:\.\d+)?)\s*"
    r"(?P<from>[a-zA-Z°/ ]+?)\s*[?!.]*$",
    re.IGNORECASE,
)


def try_conversion_question(message: str):
    """Answer an unambiguous unit conversion, or return None.

    Both units must be recognised. That is what stops "I ran 5 miles in an
    hour" or "5 apples in the bag" from being treated as a conversion.
    """
    text = " ".join((message or "").strip().split())

    match = _CONVERSION_RE.match(text)
    if match:
        source = match.group("from").strip()
        target = match.group("to").strip()
        if is_unit(source) and is_unit(target):
            return convert_units(match.group("value"), source, target)

    match = _HOW_MANY_RE.match(text)
    if match:
        source = match.group("from").strip()
        target = match.group("to").strip()
        if is_unit(source) and is_unit(target):
            return convert_units(match.group("value"), source, target)

    return None


# ── Tool wrappers ───────────────────────────────────────────────────────


def _coerce_int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def date_math_tool(operation: str, date: str = "", end_date: str = "", days=0) -> str:
    """Tool entry point for date arithmetic."""
    op = (operation or "").strip().lower().replace("-", "_")
    if op in ("days_until", "until", "days_to"):
        answer = days_until(date)
    elif op in ("add_days", "add", "date_after"):
        amount = _coerce_int(days)
        if amount is None:
            return "I need a whole number of days."
        answer = add_days(amount, base=date)
    elif op in ("weekday", "day_of_week", "weekday_of"):
        answer = weekday_of(date)
    elif op in ("days_between", "between"):
        answer = days_between(date, end_date)
    else:
        return (
            "Unknown date operation. Use days_until, add_days, weekday "
            "or days_between."
        )

    if answer is None:
        return (
            "I couldn't read that date. Use YYYY-MM-DD or a form like "
            "'25 December 2026'."
        )
    return answer


date_math_tool_sync = date_math_tool


def convert_units_tool(value, from_unit: str, to_unit: str) -> str:
    """Tool entry point for unit conversion."""
    answer = convert_units(value, from_unit, to_unit)
    if answer is None:
        return (
            f"I don't recognise one of those units: '{from_unit}' or "
            f"'{to_unit}'. Try a full name such as kilometres, miles, "
            "kilograms, pounds, litres or Celsius."
        )
    return answer


convert_units_tool_sync = convert_units_tool
