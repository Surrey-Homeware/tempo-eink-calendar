import fnmatch
import json
import logging
import os
import shutil
import threading
import time

from PIL import Image

from utils.clock_utils import (changed_region, clock_lines, draw_clock, get_clock_settings, get_now,
                               FULL_REFRESH_INTERVAL_SECONDS)
from utils.eink_sim import simulate_eink
from utils.image_utils import resize_image, change_orientation, apply_image_enhancement
from display.mock_display import MockDisplay

logger = logging.getLogger(__name__)

# Try to import hardware displays, but don't fail if they're not available
try:
    from display.inky_display import InkyDisplay
except ImportError:
    logger.info("Inky display not available, hardware support disabled")

try:
    from display.waveshare_display import WaveshareDisplay
except ImportError:
    logger.info("Waveshare display not available, hardware support disabled")

class DisplayManager:

    """Manages the display and rendering of images."""

    def __init__(self, device_config):

        """
        Initializes the display manager and selects the correct display type 
        based on the configuration.

        Args:
            device_config (object): Configuration object containing display settings.

        Raises:
            ValueError: If an unsupported display type is specified.
        """
        
        self.device_config = device_config

        # display_image() and redraw_clock() are called from different threads
        self._lock = threading.RLock()
        self._base_image = None          # last image without the clock overlay
        self._base_image_settings = []
        self._shown_clock = None         # what clock is on screen (see _wanted_clock), None if no clock
        self._shown_image = None         # final (post-rotation/resize) image currently on the panel
        self._last_full_refresh = None   # time.monotonic() of the last full-screen refresh

        # The preview shows the image with the clock on it. Before anything has been displayed with the
        # clock (e.g. just after upgrading) it is simply the plain image.
        preview, plain = device_config.current_preview_file, device_config.current_image_file
        if not os.path.exists(preview) and os.path.exists(plain):
            shutil.copyfile(plain, preview)

        display_type = device_config.get_config("display_type", default="inky")

        if display_type == "mock":
            self.display = MockDisplay(device_config)
        elif display_type == "inky":
            self.display = InkyDisplay(device_config)
        elif fnmatch.fnmatch(display_type, "epd*in*"):  
            # derived from waveshare epd - we assume here that will be consistent
            # otherwise we will have to enshring the manufacturer in the 
            # display_type and then have a display_model parameter.  Will leave
            # that for future use if the need arises.
            #
            # see https://github.com/waveshareteam/e-Paper
            self.display = WaveshareDisplay(device_config)
        else:
            raise ValueError(f"Unsupported display type: {display_type}")

    def display_image(self, image, image_settings=[]):
        
        """
        Delegates image rendering to the appropriate display instance.

        The clock overlay (if enabled) is drawn on the image before it is
        rotated/resized, so its corner is relative to how the picture is viewed.

        Args:
            image (PIL.Image): The image to be displayed.
            image_settings (list, optional): List of settings to modify image rendering.

        Raises:
            ValueError: If no valid display instance is found.
        """

        if not hasattr(self, "display"):
            raise ValueError("No valid display instance initialized.")

        with self._lock:
            # Keep a clean copy so the clock can be redrawn later on its own
            self._base_image = image.copy()
            self._base_image_settings = list(image_settings)
            logger.info(f"Saving image to {self.device_config.current_image_file}")
            self._base_image.save(self.device_config.current_image_file)
            self._render(self._base_image, self._base_image_settings)

    def redraw_clock(self):

        """
        Re-renders the last image with an up to date clock overlay.

        Does nothing (returns False) if the clock text, position and enabled
        state are the same as what is already on screen, because every redraw
        is a full panel refresh.

        Returns:
            bool: True if the display was refreshed.
        """

        if not hasattr(self, "display"):
            return False

        with self._lock:
            if self._shown_clock == self._wanted_clock():
                return False

            if self._base_image is None:
                # e.g. after a restart: the plain image from the last time the plugin image was displayed
                path = self.device_config.current_image_file
                if not os.path.exists(path):
                    return False
                with Image.open(path) as img:
                    self._base_image = img.copy()
                self._base_image_settings = []

            logger.info("Redrawing clock overlay")
            return self._render(self._base_image, self._base_image_settings, partial_ok=True)

    @property
    def supports_partial_refresh(self):
        """True if the display can refresh just a rectangle."""
        return bool(getattr(getattr(self, "display", None), "supports_partial_refresh", False))

    def _partial_allowed(self, image):
        """Whether a clock-only update may refresh just the changed rectangle."""
        if not self.supports_partial_refresh:
            return False
        if not get_clock_settings(self.device_config).get("partial_refresh", True):
            return False
        if self._shown_image is None or self._shown_image.size != image.size:
            return False
        # Partial refreshes slowly fade colours, so do a full refresh regularly
        return (time.monotonic() - self._last_full_refresh) < FULL_REFRESH_INTERVAL_SECONDS

    def _wanted_clock(self):
        """Returns (lines, position, margin, margin_vertical) for the clock as it should be shown now, or None if disabled."""
        clock = get_clock_settings(self.device_config)
        if not clock["enabled"]:
            return None
        lines = clock_lines(clock, get_now(self.device_config))
        return (lines, clock["position"], clock["margin"], clock["margin_vertical"])

    def _render(self, base_image, image_settings, partial_ok=False):
        """Applies the clock overlay and display processing, then sends the result to the device.

        With partial_ok (a clock-only update) and a display that supports it, only the rectangle
        that changed since the last image is refreshed. Returns True if the display was refreshed.
        """
        wanted = self._wanted_clock()
        image = draw_clock(base_image, *wanted) if wanted else base_image

        # Save the image with the clock on it (used for the web preview)
        preview = simulate_eink(image) if getattr(self.display, "simulates_eink", False) else image
        preview.save(self.device_config.current_preview_file)

        # Resize and adjust orientation
        image = change_orientation(image, self.device_config.get_config("orientation"))
        image = resize_image(image, self.device_config.get_resolution(), image_settings)
        if self.device_config.get_config("inverted_image"): image = image.rotate(180)
        image = apply_image_enhancement(image, self.device_config.get_config("image_settings"))

        region = None
        if partial_ok and self._partial_allowed(image):
            region = changed_region(self._shown_image, image)
            if region is None:
                logger.info("Nothing changed on the panel, skipping refresh")
                self._shown_clock = wanted
                return False

        # Pass to the concrete instance to render to the device.
        self.display.display_image(image, image_settings, region=region)
        if region is None:
            self._last_full_refresh = time.monotonic()
        self._shown_image = image.copy()
        self._shown_clock = wanted
        return True
