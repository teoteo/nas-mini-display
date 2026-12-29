"""Palette, threshold color scales and font loading."""

from __future__ import annotations

import colorsys
import logging
import os

# Drawing happens on a 2x canvas (1920x752) which is then downscaled to 960x376:
# it is the simplest way to get antialiased edges and curves with Pillow.
SCALE = 2
W, H = 960 * SCALE, 376 * SCALE

BG = (0, 0, 0)
FG = (255, 255, 255)
GRID = (108, 108, 108)
MUTED = (150, 150, 150)

# ------------------------------------------------------------------ geometry
PLOT_L = 118            # left edge of the plot area (2x coordinates)
PLOT_R = 1512           # right edge
PLOT_TOP = 131          # 100% line
PLOT_BOT = 592          # 0% line
AXIS_X = 1560           # x of the scale labels on the right

FS_AXIS = 74            # "100°C" / "0%"
FS_VALUE = 62           # number above the bar
FS_LABEL = 84           # label below the bar
FS_TITLE = 72           # page title
FS_SMALL = 46


# --------------------------------------------------------------------- colors
def hex2rgb(c) -> tuple[int, int, int]:
    if isinstance(c, (tuple, list)):
        return tuple(int(x) for x in c[:3])
    c = str(c).lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t: float) -> tuple[int, int, int]:
    a, b = hex2rgb(a), hex2rgb(b)
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


WARM_TINT = "#FFE9C0"
COOL_TINT = "#E6F6FF"


def tint(color, amount: float = 0.62) -> tuple[int, int, int]:
    """Lightened version used at the bottom of the bars (vertical gradient)."""
    r, g, b = hex2rgb(color)
    h, _, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    hue = h * 360
    base = WARM_TINT if (hue < 70 or hue > 330) else COOL_TINT
    return mix((r, g, b), base, amount)


class Scale:
    """Banded color scale.

    Stops with the same abscissa produce a hard jump: that is how the bar
    changes color exactly at the required threshold (60/80, 75/88).
    """

    def __init__(self, stops):
        self.stops = [(float(v), hex2rgb(c)) for v, c in stops]

    def color(self, v: float | None) -> tuple[int, int, int]:
        if v is None:
            return hex2rgb("#606060")
        st = self.stops
        if v <= st[0][0]:
            return st[0][1]
        if v >= st[-1][0]:
            return st[-1][1]
        seg = None
        for i in range(len(st) - 1):
            x0, x1 = st[i][0], st[i + 1][0]
            if x0 <= v <= x1 and x1 > x0:
                seg = i
        if seg is None:
            return st[-1][1]
        x0, c0 = st[seg]
        x1, c1 = st[seg + 1]
        t = (v - x0) / (x1 - x0)
        return mix(c0, c1, t)


# Required thresholds:
#   HDD/NVMe : light blue <=60, yellow 60-80, red >80
#   CPU/GPU  : blue <=75, yellow 75-88, red >88
DEFAULT_SCALES = {
    "storage": [[0, "#7FD8FF"], [60, "#12A8F0"],
                [60, "#FFDD4D"], [80, "#FF9A0A"],
                [80, "#FF4438"], [100, "#F01008"]],
    "cpu": [[0, "#7EC8FF"], [75, "#1665F5"],
            [75, "#FFDD4D"], [88, "#FF9A0A"],
            [88, "#FF4438"], [100, "#F01008"]],
    # vertical gradient of the area charts: green at the bottom, red at the top
    "load": [[0, "#7BE05A"], [40, "#C8DE33"], [62, "#EAD622"],
             [82, "#FFA22B"], [100, "#FF3B30"]],
    "percent": [[0, "#34D399"], [60, "#FFDD4D"], [85, "#FF9A0A"], [95, "#FF4438"]],
}


def build_scales(cfg: dict | None = None) -> dict[str, Scale]:
    stops = dict(DEFAULT_SCALES)
    for k, v in ((cfg or {}).get("scales") or {}).items():
        if not k.startswith("_"):           # the "_nota" keys are comments
            stops[k] = v
    return {k: Scale(v) for k, v in stops.items()}


# ---------------------------------------------------------------------- font
# The bundled font comes first, so the dashboard never depends on files outside the
# package (an external folder that is renamed or removed would otherwise silently drop
# the text to Pillow's tiny bitmap font after the next restart).
_FONT_DIRS = [
    os.path.join(os.path.dirname(__file__), "fonts"),
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/root/aoostar-rs/fonts",
]
_CANDIDATES = ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "HarmonyOS_Sans_SC_Bold.ttf"]

_cache: dict[tuple[str, int], object] = {}
_font_path: str | None = None


def set_font(path: str | None) -> None:
    global _font_path
    _font_path = path
    _cache.clear()


def _resolve() -> str | None:
    if _font_path and os.path.exists(_font_path):
        return _font_path
    for d in _FONT_DIRS:
        for name in _CANDIDATES:
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
    return None


_warned = False


def _warn_missing_font() -> None:
    global _warned
    _warned = True
    logging.getLogger(__name__).warning(
        "no TrueType font found (looked for %s in %s): falling back to Pillow's "
        "default bitmap font, text will be tiny", ", ".join(_CANDIDATES), ", ".join(_FONT_DIRS))


def font(size: int):
    from PIL import ImageFont

    key = (_font_path or "", size)
    if key not in _cache:
        p = _resolve()
        if p:
            _cache[key] = ImageFont.truetype(p, size)
        else:
            if not _warned:
                _warn_missing_font()
            _cache[key] = ImageFont.load_default()
    return _cache[key]
