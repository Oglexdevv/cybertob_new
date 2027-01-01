# 🧠 WEATHER TOOL — Open-Meteo API
#
# Fetches current conditions and a short daily forecast for a location
# using Open-Meteo's free API (no API key required, no rate limits, no
# tracking).
#
# Privacy design
# --------------
# Place names are resolved locally with backend/core/geocoding.py, which
# uses a bundled GeoNames dataset. The city/country text therefore never
# leaves this laptop. Only the rounded latitude/longitude (2 decimals,
# roughly a 1 km grid) is sent to Open-Meteo. That is enough for a
# forecast and deliberately not enough to identify a home address.
#
# If a place is not in the local dataset, the tool says so. The old
# remote geocoder can be re-enabled explicitly with
# WEATHER_REMOTE_GEOCODING=true, but that sends the place name to a
# third party and is off by default.
#
# Honesty rules
# -------------
# - The result always carries the observation time Open-Meteo reports,
#   so "17°C" is not mistaken for a live thermometer reading hours later.
# - A question about tomorrow, the weekend or a weekday is answered from
#   the daily forecast, never from current conditions.
# - If the daily series is missing, the answer says so instead of
#   pretending the current reading is tomorrow's weather.
#
# Open-Meteo: https://open-meteo.com/
# - Free for non-commercial use
# - No API key needed
# - GDPR compliant, no tracking

import datetime

import httpx
import time
import threading

from backend.core.config import (
    WEATHER_CACHE_MINUTES,
    WEATHER_ENABLED,
    WEATHER_REMOTE_GEOCODING,
)
from backend.core.geocoding import geocode_local
from backend.core.logger import log, text_fingerprint

_OPEN_METEO_GEOCODE_ENDPOINT = "https://geocoding-api.open-meteo.com/v1/search"
_OPEN_METEO_WEATHER_ENDPOINT = "https://api.open-meteo.com/v1/forecast"

# In-memory cache: {(lat_rounded, lon_rounded): (timestamp, weather_data)}
_weather_cache = {}
_cache_lock = threading.Lock()

# WMO weather interpretation codes used by Open-Meteo.
_WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Light snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Light snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

_WEEKDAY_INDEX = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
_WEEKDAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTH_SHORT = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _describe(code) -> str:
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    return _WEATHER_CODES.get(code, "Unknown")


def _normalize_when(when: str) -> str:
    key = (when or "now").strip().lower().replace(" ", "_")
    if key in ("today", "tonight"):
        return "today"
    if key == "tomorrow":
        return "tomorrow"
    if key in ("day_after_tomorrow", "dayaftertomorrow"):
        return "day_after_tomorrow"
    if key in ("weekend", "this_weekend"):
        return "weekend"
    if key in _WEEKDAY_INDEX:
        return key
    return "now"


def _parse_date(value):
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _short_date(value) -> str:
    day = _parse_date(value)
    if not day:
        return str(value or "")
    return f"{_WEEKDAY_SHORT[day.weekday()]} {day.day} {_MONTH_SHORT[day.month - 1]}"


def _observed_time(value):
    """Turn "2026-11-18T21:45" into "21:45"; None when absent."""
    text = str(value or "")
    if "T" not in text:
        return None
    clock = text.split("T", 1)[1][:5]
    return clock if len(clock) == 5 else None


def _series_value(series, index):
    if not isinstance(series, list) or index >= len(series):
        return None
    return series[index]


def _round_temperature(value):
    if value is None:
        return None
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _build_days(daily: dict) -> list:
    """Turn Open-Meteo's column arrays into one dict per day."""
    times = daily.get("time") or []
    days = []
    for index, day in enumerate(times):
        code = _series_value(daily.get("weather_code"), index)
        days.append(
            {
                "date": day,
                "weekday": (
                    _WEEKDAY_SHORT[_parse_date(day).weekday()]
                    if _parse_date(day)
                    else ""
                ),
                "high": _round_temperature(
                    _series_value(daily.get("temperature_2m_max"), index)
                ),
                "low": _round_temperature(
                    _series_value(daily.get("temperature_2m_min"), index)
                ),
                "rain_chance": _series_value(
                    daily.get("precipitation_probability_max"), index
                ),
                "code": code,
                "description": _describe(code),
                "sunrise": _series_value(daily.get("sunrise"), index),
                "sunset": _series_value(daily.get("sunset"), index),
            }
        )
    return days


def _get_cached_weather(lat: float, lon: float) -> dict | None:
    """Get cached weather if still valid."""
    with _cache_lock:
        key = (round(lat, 2), round(lon, 2))
        if key in _weather_cache:
            timestamp, data = _weather_cache[key]
            if time.time() - timestamp < WEATHER_CACHE_MINUTES * 60:
                # Coordinates are a precise home/work location. Log that
                # the cache was used, never where it was for.
                log("Weather cache hit")
                return data
            else:
                # Expired
                del _weather_cache[key]
    return None


def _set_cached_weather(lat: float, lon: float, data: dict):
    """Cache weather data."""
    with _cache_lock:
        key = (round(lat, 2), round(lon, 2))
        _weather_cache[key] = (time.time(), data)
        log("Weather cached")


def _geocode_location(query: str) -> tuple[float, float, str] | None:
    """
    Convert a location query (city name, "city, country", etc.) to
    latitude, longitude, and display name.

    Local lookup first: no network request, so the place name stays on
    this machine. The remote Open-Meteo fallback is opt-in only.
    """
    local = geocode_local(query)
    if local:
        return local

    if not WEATHER_REMOTE_GEOCODING:
        # Fingerprint only — the raw query may contain a home address.
        log(f"Offline geocoding found no match ({text_fingerprint(query)})")
        return None

    log("Remote geocoding fallback used (WEATHER_REMOTE_GEOCODING=true)", level="warning")
    params = {
        "name": query,
        "count": 1,
        "language": "en",
        "format": "json",
    }

    try:
        response = httpx.get(_OPEN_METEO_GEOCODE_ENDPOINT, params=params, timeout=10.0)
        response.raise_for_status()
        data = response.json()

        results = data.get("results", [])
        if not results:
            log(f"Geocoding returned no results for query ({text_fingerprint(query)})")
            return None

        location = results[0]
        lat = location.get("latitude")
        lon = location.get("longitude")
        if lat is None or lon is None:
            # The API returned a result without coordinates. Treat it as
            # a miss instead of letting round(None) crash the chat turn.
            log("Open-Meteo geocoding returned no coordinates", level="error")
            return None
        name = location.get("name", "")
        country = location.get("country", "")
        admin1 = location.get("admin1", "")  # State/province

        # Build display name
        display_parts = [name]
        if admin1:
            display_parts.append(admin1)
        if country:
            display_parts.append(country)
        display_name = ", ".join(display_parts)

        return (lat, lon, display_name)

    except httpx.HTTPStatusError as e:
        log(f"Open-Meteo geocoding HTTP error: {e.response.status_code}", level="error")
        return None
    except Exception as e:
        # str(e) can contain the request URL, whose query string is the
        # user's location. Keep the exception type only.
        log(f"Open-Meteo geocoding failed: {type(e).__name__}", level="error")
        return None


def get_weather(query: str, when: str = "now") -> dict | None:
    """
    Get current weather and a short daily forecast for a location query.

    `when` only affects formatting; the same API payload answers "now",
    "tomorrow" and "this weekend". Returns None when the location is
    unknown or the service is unavailable.
    """
    if not WEATHER_ENABLED:
        log("Weather requested but WEATHER_ENABLED is false")
        return None

    # Geocode the location locally (or via the opt-in fallback).
    geo_result = _geocode_location(query)
    if not geo_result:
        return None

    lat, lon, display_name = geo_result
    # Round before caching or sending. Two decimals is roughly 1 km:
    # enough for a forecast, not enough to pinpoint a building.
    lat = round(float(lat), 2)
    lon = round(float(lon), 2)

    # Check cache first
    cached = _get_cached_weather(lat, lon)
    if cached:
        result = dict(cached)
        result["location"] = display_name
        result["from_cache"] = True
        return result

    # Fetch fresh weather. "current" is Open-Meteo's modern parameter and
    # includes apparent_temperature, the real "feels like" value. The old
    # current_weather parameter had no such field, which is why this tool
    # used to print the dry-bulb temperature twice.
    #
    # The daily series is what makes "tomorrow" and "this weekend"
    # answerable. It is fetched in the same request, so asking a
    # date-specific question costs no extra network call or quota.
    params = {
        "latitude": lat,
        "longitude": lon,
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "weather_code,wind_speed_10m,wind_direction_10m,pressure_msl"
        ),
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,sunrise,sunset"
        ),
        "forecast_days": 8,
        "timezone": "auto",
    }

    try:
        response = httpx.get(_OPEN_METEO_WEATHER_ENDPOINT, params=params, timeout=10.0)
        response.raise_for_status()
        data = response.json()

        # Extract current weather, with a fallback for an older/partial
        # response so a missing field never turns into a crash.
        current = data.get("current") or {}
        legacy = data.get("current_weather") or {}
        hourly = data.get("hourly") or {}
        daily = data.get("daily") or {}

        temperature = current.get("temperature_2m", legacy.get("temperature"))
        apparent = current.get("apparent_temperature")
        humidity = current.get("relative_humidity_2m")
        pressure = current.get("pressure_msl")
        wind_speed = current.get("wind_speed_10m", legacy.get("windspeed"))
        wind_deg = current.get("wind_direction_10m", legacy.get("winddirection"))

        if humidity is None and hourly.get("relative_humidity_2m"):
            humidity = hourly["relative_humidity_2m"][0]
        if pressure is None and hourly.get("pressure_msl"):
            pressure = hourly["pressure_msl"][0]

        weather_code = current.get("weather_code", legacy.get("weathercode", 0))
        description = _describe(weather_code)

        temperature = _round_temperature(
            temperature if temperature is not None else 0
        )
        feels_like = (
            _round_temperature(apparent)
            if apparent is not None
            else temperature
        )

        result = {
            "location": display_name,
            "temperature": temperature,
            "feels_like": feels_like,
            "humidity": humidity,
            "pressure": pressure,
            "description": description,
            "icon": None,  # Open-Meteo doesn't provide icons
            "wind_speed": wind_speed,
            "wind_deg": wind_deg,
            "observed_at": _observed_time(current.get("time")),
            "days": _build_days(daily),
            "timezone": data.get("timezone"),
            "from_cache": False,
        }

        _set_cached_weather(lat, lon, result)
        return result

    except httpx.HTTPStatusError as e:
        log(f"Open-Meteo weather HTTP error: {e.response.status_code}", level="error")
        return None
    except Exception as e:
        # The forecast URL contains the exact latitude/longitude.
        log(f"Open-Meteo weather fetch failed: {type(e).__name__}", level="error")
        return None


def _rain_phrase(day: dict):
    chance = day.get("rain_chance")
    try:
        chance = int(chance)
    except (TypeError, ValueError):
        return ""
    return f", {chance}% chance of rain"


def _select_days(weather: dict, key: str) -> list:
    days = weather.get("days") or []
    if not days:
        return []
    if key == "tomorrow":
        return days[1:2]
    if key == "day_after_tomorrow":
        return days[2:3]
    if key == "weekend":
        for index, day in enumerate(days):
            parsed = _parse_date(day.get("date"))
            if parsed and parsed.weekday() == 5:  # Saturday
                return days[index:index + 2]
        return []
    if key in _WEEKDAY_INDEX:
        wanted = _WEEKDAY_INDEX[key]
        for day in days:
            parsed = _parse_date(day.get("date"))
            if parsed and parsed.weekday() == wanted:
                return [day]
        return []
    return []


def _format_current_block(weather: dict, lines: list) -> None:
    temperature = weather.get("temperature")
    feels_like = weather.get("feels_like")
    if (
        temperature is not None
        and feels_like is not None
        and abs(feels_like - temperature) >= 1
    ):
        lines.append(
            f"  Temperature: {temperature}°C (feels like {feels_like}°C)"
        )
    elif temperature is not None:
        lines.append(f"  Temperature: {temperature}°C")
    if weather.get("description"):
        lines.append(f"  Condition: {weather['description']}")

    days = weather.get("days") or []
    if days:
        today = days[0]
        high = today.get("high")
        low = today.get("low")
        if high is not None and low is not None:
            lines.append(
                f"  Today: high {high}°C, low {low}°C"
                + _rain_phrase(today)
            )

    observed = weather.get("observed_at")
    if observed:
        lines.append(f"  As of {observed} local time")

    if weather.get("humidity") is not None:
        lines.append(f"  Humidity: {weather['humidity']}%")
    if weather.get("pressure") is not None:
        lines.append(f"  Pressure: {weather['pressure']} hPa")
    if weather.get("wind_speed") is not None:
        lines.append(f"  Wind: {weather['wind_speed']} km/h")


def _format_single_day(day: dict, lines: list) -> None:
    high = day.get("high")
    low = day.get("low")
    if high is not None and low is not None:
        lines.append(f"  High: {high}°C, low {low}°C")
    elif high is not None:
        lines.append(f"  High: {high}°C")
    if day.get("description"):
        lines.append(f"  Condition: {day['description']}")
    chance = day.get("rain_chance")
    if chance is not None:
        lines.append(f"  Chance of rain: {chance}%")


def _format_day_list(days: list, lines: list) -> None:
    for day in days:
        high = day.get("high")
        low = day.get("low")
        pieces = []
        if high is not None and low is not None:
            pieces.append(f"high {high}°C, low {low}°C")
        elif high is not None:
            pieces.append(f"high {high}°C")
        if day.get("description"):
            pieces.append(day["description"].lower())
        chance = day.get("rain_chance")
        if chance is not None:
            pieces.append(f"{chance}% chance of rain")
        if not pieces:
            continue
        lines.append(f"  {_short_date(day.get('date'))}: " + ", ".join(pieces))


def format_weather_response(weather: dict, when: str = "now") -> str:
    """Format weather data into a user-friendly string.

    `when` selects the block: current conditions ("now"/"today"),
    "tomorrow", "this weekend" or a named weekday. Without a matching
    daily entry the answer stays honest instead of reusing today's
    numbers.
    """
    if not weather:
        return None

    key = _normalize_when(when)
    location = weather.get("location") or "this location"

    if key in ("now", "today"):
        lines = [f"🌤️ Weather in {location}:"]
        _format_current_block(weather, lines)
        if weather.get("from_cache"):
            lines.append("\n(Cached result)")
        return "\n".join(lines)

    days = _select_days(weather, key)
    if not days:
        lines = [f"🌤️ Weather in {location}:"]
        _format_current_block(weather, lines)
        lines.append("  I don't have a daily forecast for that day.")
        if weather.get("from_cache"):
            lines.append("\n(Cached result)")
        return "\n".join(lines)

    if key == "tomorrow":
        label = f"tomorrow ({_short_date(days[0].get('date'))})"
    elif key == "day_after_tomorrow":
        label = f"the day after tomorrow ({_short_date(days[0].get('date'))})"
    elif key == "weekend":
        label = "this weekend"
    else:
        label = _short_date(days[0].get("date"))

    lines = [f"🌤️ Weather in {location} — {label}:"]
    if len(days) == 1:
        _format_single_day(days[0], lines)
    else:
        _format_day_list(days, lines)

    if weather.get("from_cache"):
        lines.append("\n(Cached result)")
    return "\n".join(lines)


# ── Async tool wrappers ──────────────────────────────────────────────
import asyncio
from concurrent.futures import ThreadPoolExecutor

_sync_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="weather_tool_")


def _run_async_in_thread(coro):
    """Run an async coroutine in a separate thread with its own event loop."""
    def run_in_new_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    future = _sync_executor.submit(run_in_new_loop)
    return future.result()


async def get_weather_tool(query: str, when: str = "now") -> str:
    """
    Tool: Get weather for a location, for now or a named day.
    Returns formatted weather string or error message.
    """
    weather = get_weather(query, when)
    if not weather:
        return ("I couldn't get the weather for that location. "
                "The location might not be found, or the weather service is unavailable.")

    return format_weather_response(weather, when)


def get_weather_tool_sync(query: str, when: str = "now") -> str:
    """Sync wrapper for non-streaming contexts."""
    return _run_async_in_thread(get_weather_tool(query, when))
