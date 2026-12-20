# Weather icons

One SVG file per weather type. Edit them freely: the calendar reads these files on every render, so a change shows
up at the next refresh (no restart needed). Open `preview.html` in a browser to see all of them at several sizes.

| File | Shown for |
|---|---|
| `clear.svg`, `clear-night.svg` | clear sky (day / night) |
| `partly.svg`, `partly-night.svg` | mainly clear, partly cloudy (day / night) |
| `cloudy.svg` | overcast |
| `fog.svg` | fog |
| `drizzle.svg`, `rain.svg` | drizzle, rain and showers |
| `snow.svg` | snow |
| `thunder.svg` | thunderstorm |

Notes
- The icons are drawn at the size of the text next to them (22 px by default, set by `.wx-icon` in
  `render/calendar.css`); the `width`/`height` in the file don't matter, but keep a `viewBox`.
- Use colours the e-ink panel can show: black, white, red, yellow, green and blue. Anything else (greys, gradients, anti-aliased edges) is dithered into speckles of those colours, so flat fills look cleanest. `preview.html` shows each icon dithered the way the panel does it.
- Keep the file names, they are what the calendar looks for. A missing file just means no icon for that weather.
