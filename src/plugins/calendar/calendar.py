import os
from utils.app_utils import resolve_path, get_font
from plugins.base_plugin.base_plugin import BasePlugin
from plugins.calendar.constants import LOCALE_MAP, FONT_SIZES
from plugins.calendar.stream_ical import load_ics_in_date_range
from plugins.calendar.weather import DISPLAY_MODES, attach_event_weather, build_weather, load_icons
from utils.date_format import MAX_FORMAT_LENGTH, format_time
from PIL import Image, ImageColor, ImageDraw, ImageFont
import tempfile
import urllib.request
import shutil
import recurring_ical_events
import logging
import requests
from datetime import datetime, timedelta
import pytz

logger = logging.getLogger(__name__)

# The toolbar title keeps the calendar's own text (the year in the year list view) unless a different format is set
DEFAULT_TITLE_FORMAT = "YYYY"
DEFAULT_DAY_FORMAT = "MMMM D, YYYY"

class Calendar(BasePlugin):
    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params['style_settings'] = True
        template_params['locale_map'] = LOCALE_MAP
        return template_params

    def validate_settings(self, settings):
        mode = settings.get("weatherDisplay", "off")
        if mode not in DISPLAY_MODES:
            raise ValueError("Weather display option is invalid")
        if mode != "off" and not (settings.get("weatherLocation") or "").strip():
            raise ValueError("A weather location is required when weather is shown")

    def generate_image(self, settings, device_config):
        calendar_urls = settings.get('calendarURLs[]')
        calendar_colors = settings.get('calendarColors[]')
        view = settings.get("viewMode")

        if not view:
            raise RuntimeError("View is required")
        elif view not in ["timeGridDay", "timeGridWeek", "dayGridMonth", "listMonth", "listWeek", "listYear", "listDay"]:
            raise RuntimeError("Invalid view")

        if not calendar_urls:
            raise RuntimeError("At least one calendar URL is required")
        for url in calendar_urls:
            if not url.strip():
                raise RuntimeError("Invalid calendar URL")

        # Calendars switched off in the settings are skipped completely (not downloaded). Settings saved before
        # the switch existed have no states, so all of their calendars stay on.
        enabled = settings.get('calendarEnabled[]') or []
        calendar_colors = calendar_colors or []
        active = [(url, calendar_colors[i] if i < len(calendar_colors) else "#007BFF")
                  for i, url in enumerate(calendar_urls)
                  if i >= len(enabled) or enabled[i] != "false"]
        if not active:
            logger.info("All calendars are switched off, showing an empty calendar")
        calendar_urls = [url for url, _ in active]
        calendar_colors = [color for _, color in active]

        dimensions = device_config.get_resolution()
        if device_config.get_config("orientation") == "vertical":
            dimensions = dimensions[::-1]
        
        timezone = device_config.get_config("timezone", default="America/New_York")
        time_format = device_config.get_config("time_format", default="12h")
        tz = pytz.timezone(timezone)

        current_dt = datetime.now(tz)
        start, end = self.get_view_range(view, current_dt, settings)
        events = self.fetch_ics_events(calendar_urls, calendar_colors, tz, start, end)
        if not events:
            logger.warn("No events found for ics url")

        if view == 'timeGridWeek' and settings.get("displayPreviousDays") != "true":
            view = 'timeGrid'

        # Weather in the day headers and/or on each entry. Only the list views have those rows.
        weather = None
        weather_mode = settings.get("weatherDisplay", "off")
        if weather_mode in ("day", "entry", "both") and view.startswith("list"):
            daily, hourly = build_weather(settings, tz, current_dt.date(), start.date(), end.date())
            if weather_mode in ("entry", "both"):
                attach_event_weather(events, hourly)
            weather = {
                "daily": daily if weather_mode in ("day", "both") else {},
                "entries": weather_mode in ("entry", "both"),
                "onlyUntimed": settings.get("weatherDayUntimedOnly") == "true",
                "show": {key: settings.get(f"weatherShow{key.capitalize()}") == "true" for key in ("icon", "temp", "desc")},
                "icons": load_icons(),
            }

        # Custom title text, formatted from the current date. None keeps the calendar's own title.
        title_format = (settings.get("titleFormat") or DEFAULT_TITLE_FORMAT).strip()
        title_text = None
        if title_format != DEFAULT_TITLE_FORMAT:
            if len(title_format) > MAX_FORMAT_LENGTH:
                raise RuntimeError(f"Title format must be at most {MAX_FORMAT_LENGTH} characters")
            try:
                title_text = format_time(title_format, current_dt)
            except Exception as e:
                raise RuntimeError(f"Invalid title format: {e}")

        # Day headings of the list views ("December 19, 2026"). None keeps the calendar's own text.
        day_format = (settings.get("dayFormat") or DEFAULT_DAY_FORMAT).strip()
        day_labels = None
        if view.startswith("list") and day_format != DEFAULT_DAY_FORMAT:
            if len(day_format) > MAX_FORMAT_LENGTH:
                raise RuntimeError(f"Day heading format must be at most {MAX_FORMAT_LENGTH} characters")
            try:
                day_labels = {}
                day = start
                while day < end:
                    day_labels[day.strftime("%Y-%m-%d")] = format_time(day_format, day)
                    day += timedelta(days=1)
            except Exception as e:
                raise RuntimeError(f"Invalid day heading format: {e}")

        template_params = {
            "view": view,
            "day_labels": day_labels,
            "events": events,
            "title_text": title_text,
            "weather": weather,
            "current_dt": current_dt.replace(minute=0, second=0, microsecond=0).isoformat(),
            "timezone": timezone,
            "plugin_settings": settings,
            "time_format": time_format,
            "font_scale": FONT_SIZES.get(settings.get("fontSize", "normal"))
        }

        image = self.render_image(dimensions, "calendar.html", "calendar.css", template_params)

        if not image:
            raise RuntimeError("Failed to take screenshot, please check logs.")
        return image
    
    def fetch_ics_events(self, calendar_urls, colors, tz, start_range, end_range):
        parsed_events = []
        # De-duplicate events - Google sometimes duplicates specific and reoccuring events
        seen_events = set()

        for calendar_url, color in zip(calendar_urls, colors):
            events = self.fetch_calendar(calendar_url, start_range, end_range)
            contrast_color = self.get_contrast_color(color)
            for event in events:
                start, end, all_day = self.parse_data_points(event, tz)
                event_key = str(event.get("summary")) + "_" + str(event.get("dtstart"))
                if event_key not in seen_events:
                    parsed_event = {
                        "title": str(event.get("summary")),
                        "start": start,
                        "backgroundColor": color,
                        "textColor": contrast_color,
                        "allDay": all_day
                    }
                    if end:
                      parsed_event['end'] = end

                    parsed_events.append(parsed_event)
                    seen_events.add(event_key)
        return parsed_events
    
    def get_view_range(self, view, current_dt, settings):
        start = datetime(current_dt.year, current_dt.month, current_dt.day)
        if view == "timeGridDay":
            end = start + timedelta(days=1)
        elif view == "timeGridWeek":
            if settings.get("displayPreviousDays") == "true":
                week_start_day = int(settings.get("weekStartDay", 1))
                python_week_start = (week_start_day - 1) % 7
                offset = (current_dt.weekday() - python_week_start) % 7
                start = current_dt - timedelta(days=offset)
                start = datetime(start.year, start.month, start.day)
            end = start + timedelta(days=7)
        elif view == "dayGridMonth":
            start = datetime(current_dt.year, current_dt.month, 1) - timedelta(weeks=1)
            end = datetime(current_dt.year, current_dt.month, 1) + timedelta(weeks=6)
        elif view.startswith("list"):
            end = start + timedelta(weeks=2)
        return start, end
        
    def parse_data_points(self, event, tz):
        all_day = False
        dtstart = event.decoded("dtstart")
        if isinstance(dtstart, datetime):
            start = dtstart.astimezone(tz).isoformat()
        else:
            start = dtstart.isoformat()
            all_day = True

        end = None
        if "dtend" in event:
            dtend = event.decoded("dtend")
            if isinstance(dtend, datetime):
                end = dtend.astimezone(tz).isoformat()
            else:
                end = dtend.isoformat()
        elif "duration" in event:
            duration = event.decoded("duration")
            end = (dtstart + duration).isoformat()
        return start, end, all_day

    def fetch_calendar(self, calendar_url, start_range, end_range):
        try:
            with (urllib.request.urlopen(calendar_url) as response,
                  tempfile.NamedTemporaryFile(delete=True, delete_on_close=False,  suffix=".ics") as tmp_file):
                logger.info(f"Downloading .ics file at {calendar_url}")
                shutil.copyfileobj(response, tmp_file)
                tmp_file.flush()
                temp_path = tmp_file.name
                logger.info(f"Saved .ics file to {temp_path}")
                l = list(load_ics_in_date_range(temp_path, return_type="event", start=start_range, end=end_range))
                logger.info(f"Found {len(l)} events in .ics file from {calendar_url}")
                return l
        except Exception as e:
            raise RuntimeError(f"Failed to fetch iCalendar url: {str(e)}")

    def get_contrast_color(self, color):
        """
        Returns '#000000' (black) or '#ffffff' (white) depending on the contrast
        against the given color.
        """
        r, g, b = ImageColor.getrgb(color)
        # YIQ formula to estimate brightness
        yiq = (r * 299 + g * 587 + b * 114) / 1000

        return '#000000' if yiq >= 150 else '#ffffff'