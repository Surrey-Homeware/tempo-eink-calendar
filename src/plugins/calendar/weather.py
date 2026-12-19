"""Weather for the calendar plugin, from Open-Meteo (https://open-meteo.com).

Open-Meteo is free for non-commercial use and needs no API key. Its data is CC BY 4.0, so credit
"Weather data by Open-Meteo.com" where this is shown.

build_weather() returns the forecast for the days the calendar shows:
  daily:  {"2026-12-21": {"hi": 8, "lo": 3, "desc": "Light rain", "icon": "rain"}}
  hourly: {"2026-12-21T09": {"temp": 7, "desc": "Light rain", "icon": "rain"}}
Failing to reach the weather service is logged and gives no weather; it never breaks the calendar.
"""
import logging
import re
import os
import threading
import time
from datetime import timedelta

import requests

logger = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
REQUEST_TIMEOUT_SECONDS = 10
DEADLINE_SECONDS = 12   # hard limit for the whole weather lookup (the request timeout does not cover a stuck DNS lookup)
CACHE_SECONDS = 30 * 60
MAX_DAYS_AHEAD = 15   # Open-Meteo forecasts up to 16 days, counting today
MAX_DAYS_BACK = 7

DISPLAY_MODES = ("off", "day", "entry", "both")
UNITS = ("celsius", "fahrenheit")

# WMO weather interpretation codes -> (short description, icon)
WEATHER_CODES = {
    0: ("Clear", "clear"), 1: ("Mostly clear", "clear"), 2: ("Partly cloudy", "partly"), 3: ("Overcast", "cloudy"),
    45: ("Fog", "fog"), 48: ("Fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "drizzle"), 57: ("Freezing drizzle", "drizzle"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Light showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"),
    95: ("Thunderstorm", "thunder"), 96: ("Thunder, hail", "thunder"), 99: ("Thunder, hail", "thunder"),
}
NIGHT_ICONS = {"clear": "clear-night", "partly": "partly-night"}

# --- Icons: small inline SVGs (no emoji font needed), using the display's colours -----------------------
ICONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weather_icons")
ICON_NAMES = ("clear", "clear-night", "partly", "partly-night", "cloudy", "fog", "drizzle", "rain", "snow", "thunder")


def load_icons():
    """The weather icons as {name: svg text}, read from the weather_icons folder.

    They are read on every render, so an edited icon shows up at the next refresh without a restart.
    An icon whose file is missing or unreadable is left out (the weather is shown without its icon).
    """
    icons = {}
    for name in ICON_NAMES:
        path = os.path.join(ICONS_DIR, name + ".svg")
        try:
            with open(path, encoding="utf-8") as f:
                svg = f.read()
        except OSError as e:
            logger.warning(f"Weather icon {name} could not be read: {e}")
            continue
        # editors add an XML declaration and comments, which can't go inside the page
        svg = re.sub(r"<\?xml.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>", "", svg, flags=re.S).strip()
        if svg.startswith("<svg"):
            icons[name] = svg
        else:
            logger.warning(f"Weather icon {name} is not a valid SVG file, skipping it")
    return icons


_geocode_cache = {}
_forecast_cache = {}


def describe(code, is_day=True):
    """(description, icon) for a WMO weather code."""
    desc, icon = WEATHER_CODES.get(int(code), ("Unknown", "cloudy"))
    if not is_day:
        icon = NIGHT_ICONS.get(icon, icon)
    return desc, icon


def resolve_location(text):
    """(latitude, longitude) for "lat,lon" or a place name looked up with Open-Meteo's geocoding.

    Raises ValueError if the place is not found or the coordinates are out of range, and
    requests.RequestException if the lookup could not be made.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("Weather location is empty")

    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)", text)
    if match:
        lat, lon = float(match.group(1)), float(match.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"Weather coordinates out of range: {text}")
        return lat, lon

    key = text.lower()
    if key not in _geocode_cache:
        response = requests.get(GEOCODING_URL, params={"name": text, "count": 1, "language": "en", "format": "json"},
                                timeout=REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        results = response.json().get("results") or []
        if not results:
            raise ValueError(f"Weather location not found: {text}")
        _geocode_cache[key] = (results[0]["latitude"], results[0]["longitude"])
    return _geocode_cache[key]


def _fetch_forecast(lat, lon, tz_name, units, start, end):
    key = (round(lat, 3), round(lon, 3), tz_name, units, start, end)
    cached = _forecast_cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]

    response = requests.get(FORECAST_URL, params={
        "latitude": lat, "longitude": lon,
        "hourly": "temperature_2m,weather_code,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "temperature_unit": units,
        "timezone": tz_name,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
    }, timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    data = response.json()

    daily = {}
    d = data.get("daily", {})
    for day, code, hi, lo in zip(d.get("time", []), d.get("weather_code", []),
                                 d.get("temperature_2m_max", []), d.get("temperature_2m_min", [])):
        if code is None or hi is None or lo is None:
            continue
        desc, icon = describe(code)
        daily[day] = {"hi": int(round(hi)), "lo": int(round(lo)), "desc": desc, "icon": icon}

    hourly = {}
    h = data.get("hourly", {})
    for hour, temp, code, is_day in zip(h.get("time", []), h.get("temperature_2m", []),
                                        h.get("weather_code", []), h.get("is_day", [])):
        if code is None or temp is None:
            continue
        desc, icon = describe(code, bool(is_day))
        hourly[hour[:13]] = {"temp": int(round(temp)), "desc": desc, "icon": icon}

    _forecast_cache[key] = (time.monotonic(), (daily, hourly))
    return daily, hourly


def _run_with_deadline(fn, seconds):
    """Runs ``fn()`` and returns its result, re-raising its exception. Raises TimeoutError after ``seconds``.

    A lookup that is still stuck then is abandoned in its (daemon) thread, so it can never hold up a refresh.
    """
    outcome = {}

    def work():
        try:
            outcome["value"] = fn()
        except BaseException as e:  # handed back to the caller below
            outcome["error"] = e

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"weather lookup took longer than {seconds} seconds")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def build_weather(settings, tz, today, start, end):
    """Forecast for the days from ``start`` to ``end`` (dates), as (daily, hourly) dicts.

    ``tz`` is a pytz timezone and ``today`` the current date in it. Returns empty dicts if
    weather is off, out of the forecast range, or the weather service can't be reached.
    Raises RuntimeError for a location that can't be found, so the mistake is visible.
    """
    if settings.get("weatherDisplay", "off") not in DISPLAY_MODES[1:]:
        return {}, {}

    start = max(start, today - timedelta(days=MAX_DAYS_BACK))
    end = min(end, today + timedelta(days=MAX_DAYS_AHEAD))
    if start > end:
        return {}, {}

    units = settings.get("weatherUnits") if settings.get("weatherUnits") in UNITS else "celsius"
    def lookup():
        lat, lon = resolve_location(settings.get("weatherLocation"))
        return _fetch_forecast(lat, lon, tz.zone, units, start, end)

    try:
        started = time.monotonic()
        daily, hourly = _run_with_deadline(lookup, DEADLINE_SECONDS)
        logger.info(f"Weather ready: {len(daily)} days, {len(hourly)} hours ({time.monotonic() - started:.1f} s)")
        return daily, hourly
    except ValueError as e:
        raise RuntimeError(str(e))
    except (requests.RequestException, KeyError, TimeoutError) as e:
        logger.warning(f"Could not get weather, showing the calendar without it: {e}")
        return {}, {}


def attach_event_weather(events, hourly):
    """Adds the weather for each timed event's start hour as event["extendedProps"]["weather"]."""
    for event in events:
        if event.get("allDay"):
            continue
        weather = hourly.get(event["start"][:13])
        if weather:
            event["extendedProps"] = {"weather": weather}
