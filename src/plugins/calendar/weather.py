"""Weather for the calendar plugin, from Open-Meteo (https://open-meteo.com).

Open-Meteo is free for non-commercial use and needs no API key. Its data is CC BY 4.0, so credit
"Weather data by Open-Meteo.com" where this is shown.

build_weather() returns the forecast for the days the calendar shows:
  daily:  {"2026-12-21": {"hi": 8, "lo": 3, "desc": "Light rain", "icon": "rain"}}
  hourly: {"2026-12-21T09": {"temp": 7, "desc": "Light rain", "icon": "rain"}}
Failing to reach the weather service is logged and gives no weather; it never breaks the calendar.
"""
import logging
import math
import re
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
_INK, _SUN, _BLUE = "#000", "#FFD500", "#1A5CFF"
_CLOUD = '<path d="M7 19h10a4 4 0 0 0 .6-7.95A6 6 0 0 0 6.1 11.4 3.8 3.8 0 0 0 7 19z" fill="#fff"/>'
_MOON = '<path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a6.8 6.8 0 0 0 10.5 10.5z" fill="%s"/>' % _SUN


def _rays(cx, cy, r_in, r_out, count=8):
    lines = []
    for i in range(count):
        a = 2 * math.pi * i / count
        lines.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f"/>' % (
            cx + r_in * math.cos(a), cy + r_in * math.sin(a), cx + r_out * math.cos(a), cy + r_out * math.sin(a)))
    return "".join(lines)


def _svg(body):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="1em" height="1em" fill="none" '
            'stroke="%s" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">%s</svg>' % (_INK, body))


def _under_cloud(body):
    return _svg('<g transform="translate(0,-3)">%s</g>%s' % (_CLOUD, body))


ICONS = {
    "clear": _svg('<circle cx="12" cy="12" r="4.2" fill="%s"/>%s' % (_SUN, _rays(12, 12, 6.8, 9.6))),
    "clear-night": _svg(_MOON),
    "partly": _svg('<circle cx="7.5" cy="8" r="3.4" fill="%s"/>%s<g transform="translate(1.5,1.5)">%s</g>'
                   % (_SUN, _rays(7.5, 8, 5.5, 7.4), _CLOUD)),
    "partly-night": _svg('<g transform="translate(-1.5,-2.5) scale(.7)">%s</g><g transform="translate(1.5,1.5)">%s</g>'
                         % (_MOON, _CLOUD)),
    "cloudy": _svg(_CLOUD),
    "fog": _svg('<line x1="4" y1="8" x2="20" y2="8"/><line x1="6" y1="12" x2="22" y2="12"/>'
                '<line x1="4" y1="16" x2="18" y2="16"/><line x1="7" y1="20" x2="20" y2="20"/>'),
    "drizzle": _under_cloud(''.join('<circle cx="%s" cy="%s" r="1" fill="%s" stroke="none"/>' % (x, y, _BLUE)
                                    for x, y in ((8, 19), (12, 21), (16, 19)))),
    "rain": _under_cloud(''.join('<line x1="%s" y1="18" x2="%s" y2="22" stroke="%s"/>' % (x, x - 1.4, _BLUE)
                                 for x in (9, 13, 17))),
    "snow": _under_cloud(''.join('<circle cx="%s" cy="%s" r="1.3" fill="%s" stroke="none"/>' % (x, y, _BLUE)
                                 for x, y in ((8, 19), (12, 21.5), (16, 19)))),
    "thunder": _under_cloud('<polygon points="13.8,14.5 9,20.8 12.2,20.8 10.2,25 16,17.8 12.8,17.8" fill="%s"/>' % _SUN),
}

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
