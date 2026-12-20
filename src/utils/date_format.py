"""Date/time format strings shared by the clock overlay and the calendar title.

Formats use moment.js style tokens: YYYY YY MMMM MMM MM M DD D dddd ddd HH (24h) hh (12h) mm ss A (AM/PM).
"MM" directly after "HH:" or "hh:" means minutes, otherwise month. Text in [square brackets] is printed
literally, and a format containing '%' is passed to strftime as is.
"""
import re

MAX_FORMAT_LENGTH = 50

FORMAT_HELP = ('Tokens: YYYY YY MMMM MMM MM M DD D dddd ddd HH (24h) hh (12h) mm ss A (AM/PM). '
               '"MM" right after "HH:" is minutes. Put literal text in [brackets], e.g. [Updated] HH:MM. '
               'strftime codes such as %H:%M also work.')

# Tokens (moment.js style). Text inside [square brackets] is printed literally.
_TOKEN_RE = re.compile(r"\[[^\]]*\]|YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd|HH|hh|mm|ss|A")
_TOKEN_TO_STRFTIME = {
    "YYYY": "%Y", "YY": "%y",
    "MMMM": "%B", "MMM": "%b", "MM": "%m",
    "DD": "%d",
    "dddd": "%A", "ddd": "%a",
    "HH": "%H", "hh": "%I",
    "mm": "%M", "ss": "%S",
    "A": "%p",
}


def format_time(fmt, dt):
    """Format ``dt`` using ``fmt``.

    ``fmt`` uses tokens such as YYYY-MM-DD HH:MM. "MM" directly after "HH:" or
    "hh:" means minutes, otherwise month, so the default "HH:MM" works as written.
    A format containing '%' is passed to strftime as is.
    """
    if "%" in fmt:
        return dt.strftime(fmt)

    out = []
    pos = 0
    prev_token = None
    for match in _TOKEN_RE.finditer(fmt):
        between = fmt[pos:match.start()]
        out.append(between)
        token = match.group(0)
        if token.startswith("["):
            out.append(token[1:-1])
            prev_token = None
        else:
            if token == "MM" and prev_token in ("HH", "hh") and between == ":":
                token = "mm"
            if token == "M":      # month and day without a leading zero (strftime can't do that portably)
                out.append(str(dt.month))
            elif token == "D":
                out.append(str(dt.day))
            else:
                out.append(dt.strftime(_TOKEN_TO_STRFTIME[token]))
            prev_token = token
        pos = match.end()
    out.append(fmt[pos:])
    return "".join(out)
