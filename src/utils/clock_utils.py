"""Time overlay ("clock") that is drawn on top of the displayed image.

Settings live under the ``clock`` key of the device config::

    "clock": {
        "show_time": true,  "time_format": "HH:MM",      "time_font_size": 22,
        "interval_minutes": 5,
        "position": "top-right",
        "margin": 8, "margin_vertical": 8,
        "partial_refresh": true
    }

The calendar draws the date itself (its title can use a date format, see the calendar
plugin). Clock updates use a partial refresh (only the changed pixels) when the display
supports it (Inky Impression Spectra 6 with inky >= 2.7.0). Without partial refresh
every update is a full ~12 s panel refresh, which is why the interval has a larger
minimum then. Partial refreshes slowly fade colours, so a full refresh is done at
least every FULL_REFRESH_INTERVAL_SECONDS.
"""
import logging
import math
from datetime import datetime

import pytz
from PIL import ImageChops, ImageDraw, ImageFont

from utils.app_utils import get_font
from utils.date_format import MAX_FORMAT_LENGTH, format_time

logger = logging.getLogger(__name__)

POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
MIN_INTERVAL_MINUTES = 3          # full refreshes
MIN_INTERVAL_MINUTES_PARTIAL = 1  # partial refreshes
FULL_REFRESH_INTERVAL_SECONDS = 60 * 60
MAX_INTERVAL_MINUTES = 24 * 60
MIN_FONT_SIZE, MAX_FONT_SIZE = 8, 100
MAX_MARGIN = 200

DEFAULT_CLOCK = {
    "show_time": False,
    "time_format": "HH:MM",
    "time_font_size": 22,
    "interval_minutes": 5,
    "position": "top-right",
    # Gap between the screen edge and the clock text, in pixels of the 480-wide image: "margin" for the
    # left/right edge, "margin_vertical" for the top/bottom edge. The calendar's own content stops 16 px
    # from the side edges, so 8 puts the clock halfway between it and the screen edge.
    "margin": 8,
    "margin_vertical": 8,
    "partial_refresh": True,
}

def get_clock_settings(device_config):
    """Return the clock settings with defaults filled in, plus a derived ``enabled`` flag."""
    settings = dict(DEFAULT_CLOCK)
    stored = device_config.get_config("clock", default={})
    if isinstance(stored, dict):
        settings.update(stored)
        # Older configs had a single on/off switch (and a date line, since removed): show the time then
        if "show_time" not in stored and stored.get("enabled"):
            settings["show_time"] = True
        # Older configs had a single margin for every edge
        if "margin_vertical" not in stored and "margin" in stored:
            settings["margin_vertical"] = stored["margin"]
    settings["enabled"] = bool(settings["show_time"])
    return settings


def _parse_format(form, key, label):
    fmt = (form.get(key) or "").strip()
    if not fmt:
        raise ValueError(f"{label} format is required")
    if len(fmt) > MAX_FORMAT_LENGTH:
        raise ValueError(f"{label} format must be at most {MAX_FORMAT_LENGTH} characters")
    try:
        if not format_time(fmt, datetime.now()).strip():
            raise ValueError(f"{label} format produces no text")
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Invalid {label.lower()} format: {e}")
    return fmt


def _parse_int(form, key, label, low, high):
    value = str(form.get(key, "")).strip()
    if not value.isnumeric() or not low <= int(value) <= high:
        raise ValueError(f"{label} must be a whole number between {low} and {high}")
    return int(value)


def parse_clock_form(form, partial_supported=False):
    """Validate the clock fields of the settings form and return the settings dict.

    ``partial_supported`` says whether the display can do partial refreshes; it
    decides the minimum update interval. Raises ValueError with a user-facing
    message if something is invalid.
    """
    show_time = bool(form.get("clockShowTime"))

    time_format = _parse_format(form, "clockTimeFormat", "Time")
    time_size = _parse_int(form, "clockTimeSize", "Time font size", MIN_FONT_SIZE, MAX_FONT_SIZE)
    margin = _parse_int(form, "clockMargin", "Horizontal margin", 0, MAX_MARGIN)
    margin_vertical = _parse_int(form, "clockMarginV", "Vertical margin", 0, MAX_MARGIN)

    # The checkbox only exists when the display supports partial refresh
    partial = bool(form.get("clockPartial")) if partial_supported else True
    min_interval = MIN_INTERVAL_MINUTES_PARTIAL if (partial_supported and partial) else MIN_INTERVAL_MINUTES
    interval = _parse_int(form, "clockInterval", "Clock update interval (minutes)", 0, MAX_INTERVAL_MINUTES)
    if interval < min_interval:
        raise ValueError(
            f"Clock update interval must be between {min_interval} and {MAX_INTERVAL_MINUTES} minutes"
            + ("" if min_interval == MIN_INTERVAL_MINUTES_PARTIAL else " (every update is a full screen refresh)"))

    position = form.get("clockPosition")
    if position not in POSITIONS:
        raise ValueError("Clock position is invalid")

    return {
        "show_time": show_time,
        "time_format": time_format,
        "time_font_size": time_size,
        "interval_minutes": interval,
        "position": position,
        "margin": margin,
        "margin_vertical": margin_vertical,
        "partial_refresh": partial,
    }


def get_now(device_config):
    tz_str = device_config.get_config("timezone", default="UTC")
    return datetime.now(pytz.timezone(tz_str))


def seconds_until_next_tick(interval_minutes, now_ts):
    """Seconds until the next wall-clock multiple of ``interval_minutes``."""
    step = interval_minutes * 60
    return (math.floor(now_ts / step) + 1) * step - now_ts


# Sample moments used to find the widest text a format can produce (every digit and month/day name)
_WIDTH_SAMPLES = [datetime(2024, month, day, hour, minute, 48)
                  for month in range(1, 13) for day in (1, 8, 18, 22, 28)
                  for hour, minute in ((0, 0), (8, 48), (20, 28), (11, 11))]


def _widest_text(fmt, font):
    return max((format_time(fmt, d) for d in _WIDTH_SAMPLES), key=font.getlength)


def clock_lines(settings, now):
    """The lines of the clock as a tuple of (text, font_size, widest_text).

    ``widest_text`` is only used to size the label so it does not change size as digits change.
    """
    if not settings["show_time"]:
        return ()
    fmt = settings["time_format"]
    return ((format_time(fmt, now), settings["time_font_size"], fmt),)


def _font(size):
    font = get_font("Jost", size, "bold")
    return font if font is not None else ImageFont.load_default(size)


def draw_clock(image, lines, position, margin, margin_vertical):
    """Return a copy of ``image`` with the clock lines drawn in the given corner.

    ``lines`` is the result of clock_lines() (the third item of each line is a format string
    here). The text sits ``margin`` pixels from the left/right screen edge and ``margin_vertical``
    from the top/bottom one (scaled with the image size, 8 px = half the calendar's own 16 px edge
    gap on a 480 px wide image), on a white backing.
    """
    img = image.convert("RGB") if image.mode != "RGB" else image.copy()
    width, height = img.size
    scale = min(width, height) / 480
    margin, margin_vertical = round(margin * scale), round(margin_vertical * scale)
    pad, gap = round(4 * scale), round(2 * scale)

    draw = ImageDraw.Draw(img)
    measured = []  # (text, font, ink_left, ink_top, text_width, reserved_width, height)
    for text, size, fmt in lines:
        font = _font(max(6, round(size * scale)))
        l, t, r, b = draw.textbbox((0, 0), text, font=font)
        # Reserve the widest the text can get so the backing does not change as digits change
        wide_l, _, wide_r, _ = draw.textbbox((0, 0), _widest_text(fmt, font), font=font)
        measured.append((text, font, l, t, r - l, max(r - l, wide_r - wide_l), b - t))

    block_w = max(m[5] for m in measured)
    block_h = sum(m[6] for m in measured) + gap * (len(measured) - 1)
    left_side = position.endswith("left")
    x0 = margin if left_side else width - margin - block_w
    y0 = margin_vertical if position.startswith("top") else height - margin_vertical - block_h

    # White backing so the clock stays readable over the calendar and a partial refresh repaints cleanly
    draw.rectangle((x0 - pad, y0 - pad, x0 + block_w + pad - 1, y0 + block_h + pad - 1), fill="white")

    y = y0
    for text, font, ink_l, ink_t, text_w, _, h in measured:
        x = x0 if left_side else x0 + block_w - text_w
        draw.text((x - ink_l, y - ink_t), text, font=font, fill="black")
        y += h + gap
    return img


def changed_region(old, new, pad=2):
    """Bounding box (x, y, width, height) of what differs between two same-size images.

    Padded by ``pad`` pixels and clipped to the image. None if they are identical.
    """
    bbox = ImageChops.difference(old.convert("RGB"), new.convert("RGB")).getbbox()
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    left, top = max(0, left - pad), max(0, top - pad)
    right, bottom = min(new.width, right + pad), min(new.height, bottom + pad)
    return (left, top, right - left, bottom - top)
