"""Drawing primitives: rounded gradient bars and area charts."""

from __future__ import annotations

from PIL import Image, ImageDraw

from . import theme as T


# -------------------------------------------------------------------- numbers
def fmt(value: float | None, decimals: int = 1, comma: bool = True) -> str:
    if value is None:
        return "--"
    s = f"{value:.{decimals}f}"
    return s.replace(".", ",") if comma else s


class Frame:
    """1920x752 canvas; `finish()` returns the 960x376 image for the display."""

    def __init__(self):
        self.img = Image.new("RGB", (T.W, T.H), T.BG)
        self.d = ImageDraw.Draw(self.img)

    # ------------------------------------------------------------------- text
    def text(self, xy, s, size, color=T.FG, anchor="mm"):
        self.d.text(xy, s, font=T.font(size), fill=color, anchor=anchor)

    def text_fit(self, xy, s, size, max_w, color=T.FG, anchor="mm"):
        """Shrink the font size until the text fits within `max_w`."""
        f = T.font(size)
        while size > 16 and self.d.textlength(s, font=f) > max_w:
            size = int(size * 0.92)
            f = T.font(size)
        self.d.text(xy, s, font=f, fill=color, anchor=anchor)
        return size

    # ------------------------------------------------------------------- grid
    def grid(self, steps: int = 4, top=T.PLOT_TOP, bot=T.PLOT_BOT,
             left=T.PLOT_L, right=T.PLOT_R, color=T.GRID, width: int = 2):
        for i in range(steps + 1):
            y = bot + (top - bot) * i / steps
            self.d.line([(left, y), (right, y)], fill=color, width=width)

    def axis_labels(self, top_text: str, bottom_text: str, x=T.AXIS_X):
        self.text((x, T.PLOT_TOP), top_text, T.FS_AXIS, T.FG, anchor="lm")
        self.text((x, T.PLOT_BOT - 40), bottom_text, T.FS_AXIS, T.FG, anchor="lm")

    # --------------------------------------------------------------- bar
    def vbar(self, cx: float, w: float, value: float, vmin: float, vmax: float,
             color_top, color_bottom=None, top=T.PLOT_TOP, bot=T.PLOT_BOT) -> float:
        """Rounded vertical bar with gradient. Returns the top y."""
        frac = 0.0 if value is None else (value - vmin) / max(1e-6, vmax - vmin)
        frac = max(0.0, min(1.0, frac))
        h = max(w, (bot - top) * frac)          # never shorter than its diameter
        y0, y1 = bot - h, bot
        x0, x1 = cx - w / 2, cx + w / 2

        c_top = T.hex2rgb(color_top)
        c_bot = T.hex2rgb(color_bottom) if color_bottom else T.tint(c_top)

        grad = Image.new("RGB", (1, max(1, int(h))))
        gp = grad.load()
        n = grad.size[1]
        for i in range(n):
            gp[0, i] = T.mix(c_top, c_bot, i / max(1, n - 1))
        grad = grad.resize((int(w) + 1, n))

        mask = Image.new("L", grad.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, grad.size[0] - 1, grad.size[1] - 1], radius=w / 2, fill=255)
        self.img.paste(grad, (int(x0), int(y0)), mask)
        return y0

    # --------------------------------------------------------------- bar chart
    def bar_chart(self, items, scale=None, scale_for=None, unit="°C",
                  vmin=0.0, vmax=100.0, decimals=1, comma=True,
                  top_label=None, bottom_label=None, sublabels=None,
                  value_units=None, title=None):
        """items: sequence of (label, value). Layout is automatic based on the count.

        `scale_for(i, label, value)` allows a different color scale per bar
        (needed in the overview, where HDD/NVMe/RAM and CPU/GPU have different
        thresholds). `value_units` adds a suffix to the number above the bar.
        """
        items = list(items)
        n = max(1, len(items))
        inset = (T.PLOT_R - T.PLOT_L) * 0.036
        left, right = T.PLOT_L + inset, T.PLOT_R - inset
        # with few bars they do not spread to the edges: they stay grouped in the center
        step = (right - left) / max(3, n - 1) if n > 1 else 0
        cx0 = (left + right) / 2 - step * (n - 1) / 2
        slot = step if n > 1 else (right - left)
        bw = max(14, min(56, slot * 0.55))

        if title:
            self.text((T.W / 2, 62), title, T.FS_TITLE, T.FG, anchor="mm")
        self.grid()
        self.axis_labels(top_label if top_label is not None else f"{vmax:.0f}{unit}",
                         bottom_label if bottom_label is not None else f"{vmin:.0f}{unit}")

        fs_val = int(min(T.FS_VALUE, max(30, slot * 0.30)))
        fs_lab = int(min(T.FS_LABEL, max(34, slot * 0.42)))
        if n > 6 and decimals:
            decimals = 0                      # with many bars decimals are not needed

        for i, (label, value) in enumerate(items):
            cx = cx0 + step * i if n > 1 else (left + right) / 2
            sc = scale_for(i, label, value) if scale_for else scale
            y0 = self.vbar(cx, bw, value, vmin, vmax, sc.color(value))
            suffix = value_units[i] if value_units else ""
            # the number sits right above the bar, without leaving the canvas
            self.text_fit((cx, max(y0 - fs_val * 0.62, fs_val * 0.75)),
                          fmt(value, decimals, comma) + suffix, fs_val, slot * 0.95)
            self.text_fit((cx, T.PLOT_BOT + 78), str(label), fs_lab, slot * 0.98)
            if sublabels and sublabels.get(label):
                self.text_fit((cx, T.PLOT_BOT + 78 + fs_lab * 0.85),
                              sublabels[label], int(fs_lab * 0.42), slot * 0.98, T.MUTED)

    # -------------------------------------------------------------- area chart
    def area_chart(self, values, title=None, xlabels=(), vmin=0.0, vmax=100.0,
                   scale=None, unit="%", last_value=None, decimals=0, comma=True):
        """values: series ordered from oldest to newest (may contain None)."""
        top, bot = T.PLOT_TOP, T.PLOT_BOT
        left, right = T.PLOT_L, T.PLOT_R
        span = right - left

        self.grid(steps=5)
        if title:
            self.text(((left + right) / 2, 62), title, T.FS_TITLE, T.FG, anchor="mm")
        self.axis_labels(f"{vmax:.0f}{unit}", f"{vmin:.0f}{unit}")

        pts = [v for v in values if v is not None]
        if len(pts) < 2:
            self.text(((left + right) / 2, (top + bot) / 2),
                      "collecting data…", T.FS_SMALL, T.MUTED)
            self._xlabels(xlabels, left, right)
            return

        series = _fill_gaps(values)
        curve = _resample(series, int(span))          # one point per pixel
        curve = _smooth(curve, 9)

        def ypix(v):
            f = (v - vmin) / max(1e-6, vmax - vmin)
            return bot - max(0.0, min(1.0, f)) * (bot - top)

        line = [(left + i, ypix(v)) for i, v in enumerate(curve)]

        # fill: vertical "heat" gradient clipped to the area under the curve
        sc = scale or T.Scale(T.DEFAULT_SCALES["load"])
        h = int(bot - top) + 1
        grad = Image.new("RGB", (1, h))
        gp = grad.load()
        for i in range(h):
            gp[0, i] = sc.color(vmax - (vmax - vmin) * i / max(1, h - 1))
        grad = grad.resize((int(span) + 1, h))

        mask = Image.new("L", grad.size, 0)
        md = ImageDraw.Draw(mask)
        poly = [(x - left, y - top) for x, y in line]
        poly = [(poly[0][0], h)] + poly + [(poly[-1][0], h)]
        md.polygon(poly, fill=255)
        self.img.paste(grad, (int(left), int(top)), mask)

        # white outline
        self.d.line(line, fill=T.FG, width=8, joint="curve")

        if last_value is not None:
            self.text((right, 62), f"{fmt(last_value, decimals, comma)}{unit}",
                      T.FS_VALUE, T.MUTED, anchor="rm")

        self._xlabels(xlabels, left, right)

    def _xlabels(self, labels, left, right):
        """labels: strings (evenly distributed) or (fraction, text) pairs."""
        labels = list(labels)
        if not labels:
            return
        y = T.PLOT_BOT + 78
        n = len(labels)
        pairs = []
        for i, item in enumerate(labels):
            if isinstance(item, (tuple, list)) and len(item) == 2:
                pairs.append((float(item[0]), str(item[1])))
            else:
                pairs.append((i / max(1, n - 1), str(item)))
        # draw from the last one (the most important: "Now") skipping overlaps
        f = T.font(T.FS_LABEL)
        taken: list[tuple[float, float]] = []
        for frac, s in reversed(pairs):
            x = left + (right - left) * max(0.0, min(1.0, frac))
            w = self.d.textlength(s, font=f)
            anchor = "lm" if frac <= 0.02 else ("rm" if frac >= 0.98 else "mm")
            x0 = x if anchor == "lm" else (x - w if anchor == "rm" else x - w / 2)
            x1 = x0 + w
            if any(x1 + 24 > a and x0 - 24 < b for a, b in taken):
                continue
            taken.append((x0, x1))
            self.text((x, y), s, T.FS_LABEL, T.FG, anchor=anchor)

    # --------------------------------------------------- horizontal bars
    def hbars(self, rows, title=None, scale=None, unit="%"):
        """rows: (label, percentage, right_text). Used by the Storage page."""
        rows = list(rows)
        if title:
            self.text((T.W / 2, 62), title, T.FS_TITLE, T.FG, anchor="mm")
        if not rows:
            self.text((T.W / 2, T.H / 2), "no volume configured", T.FS_SMALL, T.MUTED)
            return
        sc = scale or T.Scale(T.DEFAULT_SCALES["percent"])
        top, bot = 150, 690
        n = len(rows)
        slot = (bot - top) / n
        bh = min(56.0, slot * 0.42)
        x0, x1 = 300, 1500
        for i, (label, pct, right_text) in enumerate(rows):
            cy = top + slot * i + slot / 2
            self.text_fit((260, cy), str(label), T.FS_SMALL, 240, T.FG, anchor="rm")
            self.d.rounded_rectangle([x0, cy - bh / 2, x1, cy + bh / 2],
                                     radius=bh / 2, fill=(32, 32, 32))
            w = max(bh, (x1 - x0) * max(0.0, min(1.0, pct / 100)))
            c = sc.color(pct)
            grad = Image.new("RGB", (int(w) + 1, 1))
            gpx = grad.load()
            for xx in range(grad.size[0]):
                gpx[xx, 0] = T.mix(T.tint(c, 0.35), c, xx / max(1, grad.size[0] - 1))
            grad = grad.resize((int(w) + 1, int(bh) + 1))
            mask = Image.new("L", grad.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, grad.size[0] - 1, grad.size[1] - 1], radius=bh / 2, fill=255)
            self.img.paste(grad, (int(x0), int(cy - bh / 2)), mask)
            self.text((x1 + 24, cy - bh * 0.55), f"{pct:.0f}{unit}", T.FS_SMALL, T.FG, anchor="lm")
            if right_text:
                self.text((x1 + 24, cy + bh * 0.55), right_text,
                          int(T.FS_SMALL * 0.62), T.MUTED, anchor="lm")

    # ------------------------------------------------------------------ output
    def finish(self):
        return self.img.resize((960, 376), Image.LANCZOS)


# ------------------------------------------------------------------ utilities
def _fill_gaps(values):
    vals = list(values)
    known = [i for i, v in enumerate(vals) if v is not None]
    if not known:
        return [0.0] * len(vals)
    for i in range(len(vals)):
        if vals[i] is None:
            prev = max([k for k in known if k < i], default=None)
            nxt = min([k for k in known if k > i], default=None)
            if prev is None:
                vals[i] = vals[nxt]
            elif nxt is None:
                vals[i] = vals[prev]
            else:
                t = (i - prev) / (nxt - prev)
                vals[i] = vals[prev] + (vals[nxt] - vals[prev]) * t
    return vals


def _resample(values, n):
    if n <= 1 or len(values) < 2:
        return list(values)[:n] or [0.0]
    out = []
    m = len(values) - 1
    for i in range(n):
        pos = i * m / (n - 1)
        k = int(pos)
        t = pos - k
        a = values[k]
        b = values[min(k + 1, m)]
        out.append(a + (b - a) * t)
    return out


def _smooth(values, window: int):
    if window < 3 or len(values) < window:
        return values
    half = window // 2
    out = []
    for i in range(len(values)):
        lo, hi = max(0, i - half), min(len(values), i + half + 1)
        out.append(sum(values[lo:hi]) / (hi - lo))
    return out
