# 🌦️ Tests for date-aware weather answers.
#
# The owner asked for tomorrow's weather and was shown today's current
# conditions. These tests lock in the fix:
#   - "tomorrow", "this weekend" and a weekday are parsed from the question
#   - the daily series is fetched once, in the same API call
#   - the answer for a date comes from the daily data, never from the
#     current reading
#   - a missing daily series is admitted instead of quietly reused
#
# The HTTP call is mocked throughout; nothing here needs the internet.

import pytest

import backend.core.ai_engine as ai_engine
import backend.tools.weather_tool as weather_tool
from backend.core.geocoding import geocode_local
from backend.core.sources import record_tool_source
from backend.core.weather_intent import parse_weather_request


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError("unexpected HTTP error")

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _clear_weather_cache():
    weather_tool._weather_cache.clear()
    yield
    weather_tool._weather_cache.clear()


_DAILY = {
    "time": [
        "2026-11-18",
        "2026-11-19",
        "2026-11-20",
        "2026-11-21",
        "2026-11-22",
        "2026-11-23",
        "2026-11-24",
        "2026-11-25",
    ],
    "weather_code": [3, 2, 0, 1, 3, 61, 2, 0],
    "temperature_2m_max": [21.4, 22.1, 23.0, 22.6, 21.9, 19.5, 20.8, 22.0],
    "temperature_2m_min": [14.1, 15.0, 15.5, 15.2, 14.8, 13.9, 14.0, 14.4],
    "precipitation_probability_max": [10, 20, 0, 5, 15, 80, 10, 0],
    "sunrise": ["2026-11-18T06:23"] * 8,
    "sunset": ["2026-11-18T16:38"] * 8,
}


def _payload():
    return {
        "current": {
            "time": "2026-11-18T21:45",
            "temperature_2m": 17.5,
            "apparent_temperature": 18.3,
            "relative_humidity_2m": 73,
            "weather_code": 3,
            "wind_speed_10m": 2.1,
            "pressure_msl": 1012,
        },
        "daily": _DAILY,
        "timezone": "Asia/Nicosia",
    }


# ── Intent parsing ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "question, expected",
    [
        ("what's the weather in Nicosia", ("Nicosia", "now")),
        ("what's the weather in Nicosia tomorrow", ("Nicosia", "tomorrow")),
        ("will it rain tomorrow in Limassol", ("Limassol", "tomorrow")),
        ("weather this weekend in Paphos", ("Paphos", "weekend")),
        ("what's the weather on Friday in Larnaca", ("Larnaca", "friday")),
        ("Nicosia weather", ("Nicosia", "now")),
        ("Paralimni weather tomorrow", ("Paralimni", "tomorrow")),
        ("Ayia Napa weather this weekend", ("Ayia Napa", "weekend")),
        ("what's the weather", ("", "now")),
    ],
)
def test_weather_requests_keep_the_place_and_the_day(question, expected):
    assert parse_weather_request(question) == expected


def test_place_first_weather_needs_a_real_place():
    # A short prefix before "weather" is not automatically a place. Only a
    # name the local dataset resolves may be routed this way.
    assert parse_weather_request("Write a paragraph about weather") is None
    assert parse_weather_request("Zzzzville weather") is None


def test_weather_questions_in_prose_are_still_left_to_the_model():
    assert parse_weather_request("the temperature of the sun is 5500 degrees") is None
    assert (
        parse_weather_request("Write a paragraph about weather forecasting in Greece")
        is None
    )


# ── The API call carries the daily series ────────────────────────────────

def test_daily_forecast_is_requested_in_the_same_call(monkeypatch):
    seen = {}

    def fake_geocode(query):
        return (35.1728, 33.354, "Nicosia, Cyprus")

    def fake_get(url, params=None, timeout=None):
        seen["params"] = params
        return _FakeResponse(_payload())

    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather_tool, "_geocode_location", fake_geocode)
    monkeypatch.setattr(weather_tool.httpx, "get", fake_get)

    result = weather_tool.get_weather("Nicosia")

    assert result is not None
    assert "temperature_2m_max" in seen["params"]["daily"]
    assert seen["params"]["forecast_days"] == 8
    assert result["observed_at"] == "21:45"
    assert len(result["days"]) == 8
    assert result["days"][1]["high"] == 22.1
    assert result["days"][1]["low"] == 15.0


# ── The answer uses the day that was asked about ─────────────────────────

def _weather():
    return {
        "location": "Nicosia, Cyprus",
        "temperature": 17.5,
        "feels_like": 18.3,
        "description": "Overcast",
        "humidity": 73,
        "wind_speed": 2.1,
        "observed_at": "21:45",
        "days": weather_tool._build_days(_DAILY),
        "from_cache": False,
    }


def test_tomorrow_uses_the_forecast_not_the_current_reading():
    answer = weather_tool.format_weather_response(_weather(), "tomorrow")
    assert "tomorrow" in answer
    assert "22.1°C" in answer
    assert "15.0°C" in answer
    # Today's current temperature must not be presented as tomorrow's.
    assert "17.5°C" not in answer


def test_weekend_lists_saturday_and_sunday():
    answer = weather_tool.format_weather_response(_weather(), "weekend")
    assert "this weekend" in answer
    assert "Sat 21 Nov" in answer
    assert "Sun 22 Nov" in answer
    assert "22.6°C" in answer
    assert "21.9°C" in answer


def test_a_weekday_picks_the_matching_day():
    answer = weather_tool.format_weather_response(_weather(), "friday")
    assert "Fri 20 Nov" in answer
    assert "23.0°C" in answer


def test_current_answer_shows_the_observation_time_and_todays_range():
    answer = weather_tool.format_weather_response(_weather(), "now")
    assert "17.5°C" in answer
    assert "As of 21:45 local time" in answer
    assert "high 21.4°C, low 14.1°C" in answer


def test_a_missing_daily_series_is_admitted():
    weather = _weather()
    weather["days"] = []
    answer = weather_tool.format_weather_response(weather, "tomorrow")
    assert "I don't have a daily forecast for that day." in answer


# ── Engine integration ───────────────────────────────────────────────────

def test_engine_passes_the_day_and_accepts_a_daily_answer(monkeypatch):
    engine = ai_engine.AIEngine()
    seen = {}

    def fake_weather(query, context=None, when="now"):
        seen["query"] = query
        seen["when"] = when
        return "Weather in Nicosia, Cyprus — tomorrow:\n  High: 22.1°C"

    monkeypatch.setattr(ai_engine, "WEATHER_ENABLED", True)
    monkeypatch.setattr(engine, "_get_weather_tool_sync", fake_weather)

    answer = engine._direct_tool_answer(
        "what's the weather in Nicosia tomorrow", {}
    )

    assert seen == {"query": "Nicosia", "when": "tomorrow"}
    # A daily answer has no "Temperature:" label; it must still count as a
    # real reading rather than a service failure.
    assert "High: 22.1°C" in answer


def test_a_daily_answer_is_recorded_as_a_weather_source():
    context = {}
    record_tool_source(
        context,
        "get_weather",
        {"query": "Nicosia"},
        "Weather in Nicosia, Cyprus — tomorrow:\n  High: 22.1°C",
    )
    sources = context.get("_sources") or []
    assert sources and sources[0]["type"] == "weather"


# ── Small Cyprus towns (below GeoNames cities15000) ──────────────────────

@pytest.mark.parametrize(
    "town", ["Paralimni", "Ayia Napa", "Polis", "Peyia", "Pissouri", "Latchi"]
)
def test_supplemental_cyprus_towns_resolve(town):
    result = geocode_local(town)
    assert result is not None
    assert result[2].endswith("Cyprus")
