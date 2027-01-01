# 🧠 Tests for the weather tool.
#
# Weather has two privacy properties worth locking in:
#   1. Place names are resolved locally (backend/core/geocoding.py). Tests
#      must never need the internet to check this.
#   2. Only rounded coordinates reach Open-Meteo. The HTTP call is mocked
#      here; a regression that sends the raw city name or full-precision
#      coordinates fails the test.
#
# The remote geocoder still exists as an explicit opt-in
# (WEATHER_REMOTE_GEOCODING=true). It is covered with a mocked response.

import httpx
import pytest

import backend.tools.weather_tool as weather_tool
from backend.core.geocoding import geocode_local


class _FakeResponse:
    """Minimal httpx.Response stand-in."""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.test/")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                "request failed", request=request, response=response
            )

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _clear_weather_cache():
    weather_tool._weather_cache.clear()
    yield
    weather_tool._weather_cache.clear()


# ── Local geocoding (no network) ─────────────────────────────────────────

def test_geocode_local_resolves_a_city():
    lat, lon, display_name = geocode_local("London")

    assert abs(lat - 51.51) < 0.1
    assert abs(lon - (-0.13)) < 0.1
    assert "London" in display_name


def test_geocode_local_resolves_a_country_to_its_capital():
    lat, lon, display_name = geocode_local("France")

    assert abs(lat - 48.85) < 0.1
    assert abs(lon - 2.35) < 0.1
    assert display_name == "France"


def test_geocode_local_resolves_city_and_country():
    lat, lon, display_name = geocode_local("Paris, France")

    assert abs(lat - 48.85) < 0.1
    assert abs(lon - 2.35) < 0.1
    assert "Paris" in display_name
    assert "France" in display_name


def test_geocode_local_accepts_common_exonyms():
    """New York is stored as \"New York City\" in GeoNames."""
    lat, lon, display_name = geocode_local("New York")

    assert abs(lat - 40.71) < 0.2
    assert abs(lon - (-74.01)) < 0.2
    assert "New York" in display_name


def test_geocode_local_returns_none_for_an_unknown_place():
    assert geocode_local("zzzz-not-a-real-place") is None


def test_geocode_location_does_not_touch_the_network_for_a_local_match(monkeypatch):
    def fail_on_network(*args, **kwargs):
        raise AssertionError("local geocoding must not perform a network call")

    monkeypatch.setattr(weather_tool.httpx, "get", fail_on_network)

    result = weather_tool._geocode_location("London")
    assert result is not None
    assert "London" in result[2]


def test_geocode_location_unknown_place_stays_offline_by_default(monkeypatch):
    def fail_on_network(*args, **kwargs):
        raise AssertionError("remote geocoding is off by default")

    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", False)
    monkeypatch.setattr(weather_tool.httpx, "get", fail_on_network)

    assert weather_tool._geocode_location("zzzz-not-a-real-place") is None


def test_geocode_location_remote_fallback_is_opt_in(monkeypatch):
    seen = {}

    def fake_get(url, params=None, timeout=None):
        seen["url"] = url
        seen["params"] = params
        return _FakeResponse(
            {
                "results": [
                    {
                        "latitude": 40.7,
                        "longitude": -74.0,
                        "name": "Testville",
                        "admin1": "Test State",
                        "country": "Testland",
                    }
                ]
            }
        )

    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", True)
    monkeypatch.setattr(weather_tool.httpx, "get", fake_get)

    result = weather_tool._geocode_location("zzzz-not-a-real-place")

    assert result == (40.7, -74.0, "Testville, Test State, Testland")
    assert seen["url"].endswith("/v1/search")
    assert seen["params"]["name"] == "zzzz-not-a-real-place"


# ── Forecast call (mocked HTTP) ──────────────────────────────────────────

def test_get_weather_sends_only_rounded_coordinates(monkeypatch):
    seen = {}

    def fake_geocode(query):
        return (51.5074, -0.1278, "London, United Kingdom")

    def fake_get(url, params=None, timeout=None):
        seen["url"] = url
        seen["params"] = params
        return _FakeResponse(
            {
                "current_weather": {
                    "temperature": 12.3,
                    "windspeed": 9.4,
                    "winddirection": 180,
                    "weathercode": 1,
                },
                "hourly": {
                    "relative_humidity_2m": [81],
                    "pressure_msl": [1009],
                },
            }
        )

    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather_tool, "_geocode_location", fake_geocode)
    monkeypatch.setattr(weather_tool.httpx, "get", fake_get)

    result = weather_tool.get_weather("London")

    assert result is not None
    assert result["location"] == "London, United Kingdom"
    assert result["temperature"] == 12.3
    assert result["description"] == "Mainly clear"
    assert result["humidity"] == 81
    assert result["pressure"] == 1009
    assert result["wind_speed"] == 9.4

    assert seen["url"].endswith("/v1/forecast")
    # 51.5074 -> 51.51, -0.1278 -> -0.13. The raw city name must not be
    # present anywhere in the outbound request.
    assert seen["params"]["latitude"] == 51.51
    assert seen["params"]["longitude"] == -0.13
    assert "London" not in str(seen["params"])


def test_get_weather_uses_the_cache_on_the_second_call(monkeypatch):
    calls = []

    def fake_geocode(query):
        return (12.34, 56.78, "Test City")

    def fake_get(url, params=None, timeout=None):
        calls.append(params)
        return _FakeResponse(
            {
                "current_weather": {
                    "temperature": 20.0,
                    "windspeed": 4.0,
                    "winddirection": 90,
                    "weathercode": 0,
                },
                "hourly": {},
            }
        )

    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather_tool, "_geocode_location", fake_geocode)
    monkeypatch.setattr(weather_tool.httpx, "get", fake_get)

    first = weather_tool.get_weather("Test City")
    second = weather_tool.get_weather("Test City")

    assert first is not None
    assert second is not None
    assert second["from_cache"] is True
    assert len(calls) == 1


def test_get_weather_returns_none_when_geocoding_fails(monkeypatch):
    def fail_on_network(*args, **kwargs):
        raise AssertionError("no forecast request should be made")

    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", True)
    monkeypatch.setattr(weather_tool, "WEATHER_REMOTE_GEOCODING", False)
    monkeypatch.setattr(weather_tool.httpx, "get", fail_on_network)

    assert weather_tool.get_weather("zzzz-not-a-real-place") is None


# ── Cache mechanics (using fake data, no real API call) ──────────────────

def test_weather_cache_miss_returns_none():
    """Cache miss should return None."""
    assert weather_tool._get_cached_weather(51.5, -0.1) is None


def test_weather_cache_write_then_read():
    """Write and read should work for same coordinates."""
    fake_data = {
        "location": "London, GB",
        "temperature": 15.5,
        "feels_like": 14.2,
        "humidity": 65,
        "pressure": 1013,
        "description": "Cloudy",
        "wind_speed": 3.5,
    }
    weather_tool._set_cached_weather(51.5, -0.1, fake_data)
    cached = weather_tool._get_cached_weather(51.5, -0.1)
    assert cached is not None
    assert cached["temperature"] == 15.5
    assert cached["location"] == "London, GB"


def test_weather_cache_key_rounds_to_two_decimals():
    """Cache key should round coordinates to 2 decimal places."""
    fake_data = {"temperature": 20.0}
    weather_tool._set_cached_weather(51.501, -0.101, fake_data)
    cached = weather_tool._get_cached_weather(51.504, -0.104)
    assert cached is not None
    assert cached["temperature"] == 20.0


# ── Formatting ───────────────────────────────────────────────────────────

def test_format_weather_response_handles_none():
    """format_weather_response should handle None gracefully."""
    assert weather_tool.format_weather_response(None) is None


def test_format_weather_response_formats_correctly():
    """format_weather_response should produce user-friendly output."""
    weather = {
        "location": "London, GB",
        "temperature": 15.5,
        "feels_like": 14.2,
        "humidity": 65,
        "wind_speed": 3.5,
        "description": "Cloudy",
        "from_cache": False,
    }
    formatted = weather_tool.format_weather_response(weather)
    assert "London" in formatted
    assert "15.5°C" in formatted
    assert "14.2°C" in formatted
    assert "65%" in formatted
    assert "3.5 km/h" in formatted
    assert "Cloudy" in formatted


def test_format_weather_response_shows_cache_note():
    """Cached results should show cache indicator."""
    weather = {
        "location": "London, GB",
        "temperature": 15.5,
        "feels_like": 14.2,
        "humidity": 65,
        "wind_speed": 3.5,
        "description": "Cloudy",
        "from_cache": True,
    }
    formatted = weather_tool.format_weather_response(weather)
    assert "(Cached result)" in formatted


# ── Weather disabled config ──────────────────────────────────────────────

def test_weather_disabled_returns_none(monkeypatch):
    """When WEATHER_ENABLED=false, get_weather should return None."""
    monkeypatch.setattr(weather_tool, "WEATHER_ENABLED", False)

    assert weather_tool.get_weather("London") is None
