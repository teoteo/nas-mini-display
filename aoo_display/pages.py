"""Definition of the screens and their sequence."""

from __future__ import annotations

import math
import time

from . import theme as T
from .draw import Frame, fmt
from .sensors import Item, Snapshot, _pretty_size


class Page:
    """A screen. `available` decides whether it enters the rotation."""

    kind = "page"

    def __init__(self, ctx, seconds: float, **opts):
        self.ctx = ctx
        self.seconds = float(seconds)
        self.opts = opts

    def available(self, snap: Snapshot) -> bool:
        return True

    def render(self, snap: Snapshot) -> Frame:  # pragma: no cover
        raise NotImplementedError


# ------------------------------------------------------------------ overview
class OverviewTemp(Page):
    kind = "overview_temp"

    def _agg(self, values):
        how = self.opts.get("aggregate", "max")
        if not values:
            return None
        return sum(values) / len(values) if how == "avg" else max(values)

    def _entries(self, snap: Snapshot):
        out = []
        if snap.hdd:
            v = self._agg([i.value for i in snap.hdd if i.value is not None])
            if v is not None:
                out.append(("HDD", v, "storage"))
        if snap.nvme:
            v = self._agg([i.value for i in snap.nvme if i.value is not None])
            if v is not None:
                out.append(("NVMe", v, "storage"))
        if snap.cpu_temp is not None:
            out.append(("CPU", snap.cpu_temp, "cpu"))
        if snap.gpu_temp is not None:
            out.append(("GPU", snap.gpu_temp, "cpu"))
        if snap.ram_temp is not None:
            out.append(("RAM", snap.ram_temp, "storage"))
        return out

    def available(self, snap):
        return len(self._entries(snap)) > 0

    def render(self, snap):
        f = Frame()
        entries = self._entries(snap)
        kinds = [k for _, _, k in entries]
        f.bar_chart(
            [(label, value) for label, value, _ in entries],
            scale_for=lambda i, l, v: self.ctx.scales[kinds[i]],
            unit="°C", decimals=self.ctx.decimals, comma=self.ctx.comma,
        )
        return f


# --------------------------------------------------------------- details
class DetailTemp(Page):
    """HDD1..n, NVMe1..n, CPU cores: one bar per entry."""

    kind = "detail"

    def _items(self, snap: Snapshot) -> list[Item]:
        g = self.opts.get("group")
        if g == "hdd":
            return snap.hdd
        if g == "nvme":
            return snap.nvme
        if g == "cpu":
            return snap.cpu_cores_temp or snap.cpu_cores_usage
        return []

    def _scale_name(self, snap):
        g = self.opts.get("group")
        if g == "cpu":
            return "cpu" if snap.cpu_cores_temp else "percent"
        return "storage"

    def available(self, snap):
        items = self._items(snap)
        if self.opts.get("min_items") and len(items) < self.opts["min_items"]:
            return False
        return len(items) > 0

    def render(self, snap):
        f = Frame()
        items = self._items(snap)
        g = self.opts.get("group")
        is_pct = g == "cpu" and not snap.cpu_cores_temp
        unit = "%" if is_pct else "°C"
        subs = {}
        if self.ctx.show_models and g in ("hdd", "nvme"):
            for it in items:
                if it.detail:
                    subs[it.label] = it.detail[:22]
        f.bar_chart([(i.label, i.value) for i in items],
                    self.ctx.scales[self._scale_name(snap)],
                    unit=unit, decimals=self.ctx.decimals, comma=self.ctx.comma,
                    sublabels=subs or None)
        return f


class DetailPair(Page):
    """CPU / GPU / RAM: temperature and usage side by side on the same 0-100 scale."""

    kind = "detail_pair"

    def _items(self, snap):
        g = self.opts.get("group")
        if g == "cpu":
            return [("TEMP", snap.cpu_temp, "cpu", "°C"),
                    ("USAGE", snap.cpu_usage, "percent", "%")]
        if g == "gpu":
            return [("TEMP", snap.gpu_temp, "cpu", "°C"),
                    ("USAGE", snap.gpu_usage, "percent", "%")]
        if g == "ram":
            return [("TEMP", snap.ram_temp, "storage", "°C"),
                    ("USAGE", snap.ram_usage, "percent", "%")]
        return []

    def available(self, snap):
        return any(v is not None for _, v, _, _ in self._items(snap))

    def render(self, snap):
        f = Frame()
        entries = [e for e in self._items(snap) if e[1] is not None]
        names = [e[2] for e in entries]
        f.bar_chart(
            [(label, value) for label, value, _, _ in entries],
            scale_for=lambda i, l, v: self.ctx.scales[names[i]],
            top_label="100", bottom_label="0",
            value_units=[e[3] for e in entries],
            decimals=self.ctx.decimals, comma=self.ctx.comma,
            title=self.opts.get("group", "").upper(),
        )
        if self.opts.get("group") == "ram" and snap.ram_total_gb:
            f.text((T.PLOT_R, 62),
                   f"{snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} GB",
                   T.FS_SMALL, T.MUTED, anchor="rm")
        return f


# ------------------------------------------------------------- area charts
class AreaPage(Page):
    kind = "area"

    TITLES = {
        "cpu": "CPU average usage",
        "gpu": "GPU average usage",
        "ram": "RAM average usage",
    }

    def available(self, snap):
        m = self.opts.get("metric")
        cur = {"cpu": snap.cpu_usage, "gpu": snap.gpu_usage, "ram": snap.ram_usage}.get(m)
        return cur is not None or self.ctx.history.last(m) is not None

    def render(self, snap):
        f = Frame()
        m = self.opts.get("metric", "cpu")
        hist = self.ctx.history
        cur = {"cpu": snap.cpu_usage, "gpu": snap.gpu_usage, "ram": snap.ram_usage}.get(m)
        f.area_chart(
            hist.series(m, buckets=self.ctx.graph_buckets),
            title=self.opts.get("title") or self.TITLES.get(m, m.upper()),
            xlabels=hist.xlabels(tick_minutes=self.ctx.tick_minutes),
            scale=self.ctx.scales["load"],
            unit="%",
            last_value=cur if self.ctx.show_current else None,
            decimals=0, comma=self.ctx.comma,
        )
        return f


# ---------------------------------------------------------------- network
class NetworkPage(Page):
    kind = "network"

    def available(self, snap):
        return bool(snap.net)

    def render(self, snap):
        f = Frame()
        net = snap.net
        link_mbit = float(self.opts.get("link_mbit", 2500))
        f.text((T.W / 2, 76), net.get("ip", "n/a"), 100, T.FG, anchor="mm")
        f.text((T.W / 2, 152), f"{snap.host.get('hostname', '')} · {net.get('iface', '')}",
               T.FS_SMALL, T.MUTED, anchor="mm")

        rows = [("DOWN", net.get("rx", 0.0), net.get("rx_total", 0.0), "#32C8FF"),
                ("UP", net.get("tx", 0.0), net.get("tx_total", 0.0), "#7BE05A")]
        x0, x1 = 150, 1510
        y = 288
        for label, rate, total, color in rows:
            f.text((x0, y), label, T.FS_SMALL, T.MUTED, anchor="lm")
            f.text((x0 + 190, y), _rate(rate), 88, T.hex2rgb(color), anchor="lm")
            if total is not None:      # via the Proxmox API totals are not available
                f.text((x1, y), f"tot {_pretty_size(total)}",
                       T.FS_SMALL, T.MUTED, anchor="rm")
            # bar proportional to the link speed (logarithmic scale)
            bh, by = 26, y + 74
            f.d.rounded_rectangle([x0, by, x1, by + bh], radius=bh / 2, fill=(30, 30, 30))
            cap = link_mbit * 125_000  # byte/s
            frac = 0.0 if rate <= 0 else min(1.0, math.log10(1 + rate) / math.log10(1 + cap))
            w = max(bh, (x1 - x0) * frac)
            f.d.rounded_rectangle([x0, by, x0 + w, by + bh], radius=bh / 2,
                                  fill=T.hex2rgb(color))
            y += 190

        f.text((T.W / 2, T.H - 46),
               f"uptime {snap.host.get('uptime', '')}   ·   load "
               f"{snap.host.get('load', (0, 0, 0))[0]:.2f}",
               T.FS_SMALL, T.MUTED, anchor="mm")
        return f


class StoragePage(Page):
    kind = "storage"

    def available(self, snap):
        return bool(snap.volumes)

    def render(self, snap):
        f = Frame()
        vols = list(snap.volumes)
        if self.opts.get("sort", "pct") == "pct":
            vols.sort(key=lambda v: v["pct"], reverse=True)
        max_rows = int(self.opts.get("max_rows", 8))
        hidden = max(0, len(vols) - max_rows)
        vols = vols[:max_rows]                # beyond ~8 bars the rows become unreadable
        rows = [(v["label"], v["pct"], f"{v['used_h']} / {v['total_h']}") for v in vols]
        title = self.opts.get("title", "Storage")
        if hidden:
            title += f"   (+{hidden})"
        f.hbars(rows, title=title, scale=self.ctx.scales["percent"])
        return f


def _rate(bps: float) -> str:
    units = ["B/s", "KB/s", "MB/s", "GB/s"]
    i = 0
    while bps >= 1024 and i < len(units) - 1:
        bps /= 1024
        i += 1
    return f"{bps:.1f} {units[i]}" if i else f"{bps:.0f} {units[i]}"


PAGE_TYPES = {
    "overview_temp": OverviewTemp,
    "detail": DetailTemp,
    "detail_pair": DetailPair,
    "area": AreaPage,
    "network": NetworkPage,
    "storage": StoragePage,
}


def build_pages(ctx, spec) -> list[Page]:
    pages = []
    for entry in spec:
        kind = entry.get("type")
        cls = PAGE_TYPES.get(kind)
        if not cls:
            continue
        opts = {k: v for k, v in entry.items() if k not in ("type", "seconds", "enabled")}
        if entry.get("enabled", True):
            pages.append(cls(ctx, entry.get("seconds", 5), **opts))
    return pages
