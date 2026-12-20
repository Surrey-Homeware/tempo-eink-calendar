"""Approximates how the Spectra 6 e-ink panel shows an image, for the development preview.

The panel can only show six colours. The Inky driver maps every pixel to the nearest of them and spreads the
error to the neighbouring pixels (Floyd-Steinberg), so anti-aliased edges, grey fills and gradients turn into
speckled dots. Doing the same here makes the preview show what will really be on the panel.

The colours are what the panel actually looks like (muted, not pure RGB); tweak PALETTE to match your unit.
The same palette is used by weather_icons/preview.html.
"""
from PIL import Image

# black, white, green, blue, red, yellow
PALETTE = [
    (26, 27, 38),
    (235, 235, 230),
    (45, 110, 70),
    (40, 80, 170),
    (170, 45, 40),
    (220, 200, 60),
]


def simulate_eink(image):
    """Returns an RGB copy of the image reduced to the panel's colours with error-diffusion dithering."""
    flat = [channel for colour in PALETTE for channel in colour]
    flat += flat[-3:] * (256 - len(PALETTE))
    palette_image = Image.new("P", (1, 1))
    palette_image.putpalette(flat)
    return image.convert("RGB").quantize(palette=palette_image, dither=Image.Dither.FLOYDSTEINBERG).convert("RGB")
