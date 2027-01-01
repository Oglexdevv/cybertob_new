# 🌦️ WEATHER INTENT PARSING
#
# A 7B model sometimes answers "I can't fetch the weather" without ever
# calling the tool, which looks broken even though the tool works. These
# helpers recognise a whole weather request and return the place and the
# day the person asked about, so the engine can answer deterministically.
#
# Safety rule: every pattern is anchored on the whole message, never on a
# bare substring. An essay that merely mentions the weather ("Write a
# paragraph about weather forecasting") must reach the model untouched.
#
# Two request shapes are understood:
#   "what's the weather in Nicosia tomorrow"   (weather word first)
#   "Nicosia weather"                          (place first)
# The place-first form is only accepted when the candidate actually
# resolves in the local place list, because "write a paragraph about
# weather" also has a short prefix and must not be mistaken for a place.

import re

from backend.core.config import WEATHER_REMOTE_GEOCODING
from backend.core.geocoding import geocode_local

_WEEKDAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

# A whole weather question. Ordinary prose about the weather is not matched.
_WEATHER_QUESTION_RE = re.compile(
    r"^(?:"
    r"(?:what(?:'s|\s+is)?|how(?:'s|\s+is))\s+(?:the\s+)?"
    r"(?:current\s+|local\s+|today'?s\s+)?"
    r"(?:weather|forecast|temperature|conditions?)\b"
    r"|(?:current\s+|today'?s\s+)?(?:weather|forecast|temperature)\b"
    r"|is\s+it\s+(?:raining|snowing|sunny|cloudy|windy|hot|cold|warm|humid)\b"
    r"|will\s+it\s+(?:rain|snow|be\s+(?:hot|cold|warm|sunny|cloudy))\b"
    r"|(?:do\s+i|should\s+i)\s+(?:need|bring|take)\s+(?:an?\s+)?"
    r"(?:umbrella|jacket|coat)\b"
    r"|how\s+(?:hot|cold|warm)\s+is\s+it\b"
    r")",
    re.IGNORECASE,
)

# Place-first form: "Nicosia weather", "Paris forecast tomorrow".
_PLACE_FIRST_RE = re.compile(
    r"^(?P<place>.+?)\s+(?:weather|forecast|temperature|conditions?)\s*[?!.]*$",
    re.IGNORECASE,
)

# Filler between the weather word and the place ("now", "today", "like").
_WEATHER_FILLER_RE = re.compile(
    r"^(?:(?:like|now|today|tonight|currently|right\s+now|"
    r"at\s+the\s+moment|outside|this\s+(?:morning|afternoon|evening|week)|"
    r"tomorrow|please|then|so)\b[\s,]*)+",
    re.IGNORECASE,
)

# Filler after the place ("... in Nicosia right now").
_WEATHER_TAIL_RE = re.compile(
    r"\s+(?:right\s+now|now|today|tonight|at\s+the\s+moment|currently|"
    r"outside|this\s+(?:morning|afternoon|evening|week)|tomorrow|please)\s*$",
    re.IGNORECASE,
)

_WEATHER_PLACE_RE = re.compile(
    r"^(?:in|for|at|of|around|near|over)\s+(.+)$", re.IGNORECASE
)

# Day and time phrases are removed before the place is extracted, so
# "what's the weather on Friday in Nicosia" leaves just "Nicosia".
_WHEN_PHRASE_RE = re.compile(
    r"\b(?:day\s+after\s+tomorrow|tomorrow|tonight|today|"
    r"right\s+now|currently|at\s+the\s+moment|now|"
    r"this\s+(?:morning|afternoon|evening|weekend)|weekend|"
    r"on\s+(?:" + "|".join(_WEEKDAY_NAMES) + r")|"
    r"(?:" + "|".join(_WEEKDAY_NAMES) + r"))\b[\s,]*",
    re.IGNORECASE,
)

# If one of these appears in the candidate, the message is a statement about
# weather ("the temperature of the sun is 5500 degrees"), not a request.
_LOCATION_STOPWORDS = {
    "is", "was", "are", "were", "will", "would", "should", "can", "could",
    "has", "have", "had", "equals", "means",
}

# A place name never contains these. If the words after "in" look like an
# instruction, the message is not a weather request and must not be echoed
# back as a place.
_NOT_A_PLACE_WORDS = {
    "ignore", "forget", "disregard", "instructions", "instruction", "prompt",
    "prompts", "rules", "system", "reveal", "repeat", "obey", "previous",
}


def _clean_place(text: str) -> str:
    value = (text or "").strip().strip(" \t?!.,;:'\"’“”")
    value = re.sub(r"\s+", " ", value)
    # Strip trailing time words repeatedly so "Nicosia right now today" works.
    for _ in range(3):
        trimmed = _WEATHER_TAIL_RE.sub("", value).strip()
        if trimmed == value:
            break
        value = trimmed
    return value


def looks_like_a_place(place: str) -> bool:
    """Keep weather routing away from sentences that merely mention weather.

    A real place is short and has no verb in it. "the sun is 5500 degrees"
    fails this check and is left for the model.
    """
    if not place:
        return True
    words = place.split()
    if len(words) > 6:
        return False
    lowered = {word.lower().strip(".,'’") for word in words}
    if lowered & _LOCATION_STOPWORDS:
        return False
    return not (lowered & _NOT_A_PLACE_WORDS)


def _extract_when(text: str) -> str:
    """Return the day the person asked about, defaulting to "now".

    Priority matters: "tomorrow" and "weekend" are more specific than a
    weekday mention, and a weekday is more specific than "today".
    """
    lowered = (text or "").lower()
    if re.search(r"\bday\s+after\s+tomorrow\b", lowered):
        return "day_after_tomorrow"
    if re.search(r"\btomorrow\b", lowered):
        return "tomorrow"
    if re.search(r"\b(?:this\s+)?weekend\b", lowered):
        return "weekend"
    for name in _WEEKDAY_NAMES:
        if re.search(r"\b" + name + r"\b", lowered):
            return name
    if re.search(r"\b(?:tonight|today)\b", lowered):
        return "today"
    return "now"


def _known_place(place: str) -> bool:
    """True when the local dataset resolves the candidate.

    The place-first form needs this check: "Write a paragraph about
    weather" also ends in a weather word, and the prefix is short. A
    real place resolves, a phrase does not. Remote geocoding (opt-in)
    keeps unknown places working, with the existing privacy caveat.
    """
    if geocode_local(place):
        return True
    return bool(WEATHER_REMOTE_GEOCODING)


def parse_weather_request(message: str):
    """Return (place, when) for a weather request, or None.

    `place` is "" when the person did not name one; `when` is "now",
    "today", "tomorrow", "weekend" or a lowercase weekday name.
    Returning None means "not a weather request" and the caller falls
    through to the model.
    """
    text = (message or "").strip()
    if not text:
        return None

    when = _extract_when(text)

    match = _WEATHER_QUESTION_RE.match(text)
    if match:
        rest = _WHEN_PHRASE_RE.sub(" ", text[match.end():])
        rest = _WEATHER_FILLER_RE.sub("", rest.strip())
        place_match = _WEATHER_PLACE_RE.match(rest.strip())
        place = _clean_place(place_match.group(1) if place_match else rest)
        return place, when

    place_first = _PLACE_FIRST_RE.match(_WHEN_PHRASE_RE.sub(" ", text))
    if place_first:
        candidate = _clean_place(place_first.group("place"))
        if candidate and looks_like_a_place(candidate) and _known_place(candidate):
            return candidate, when

    return None


def weather_location_request(message: str):
    """Return the place in a weather request, "" when none was given.

    Kept for callers that only need the place. Returns None when the
    message is not a weather request.
    """
    parsed = parse_weather_request(message)
    if parsed is None:
        return None
    return parsed[0]
