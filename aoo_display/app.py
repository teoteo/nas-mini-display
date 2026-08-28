"""Main application: sensor collection, rendering and sending to the display."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time

from . import theme as T
from .history import History
from .pages import build_pages
from .sensors import SensorCollector

log = logging.getLogger("aoo-display")

DEFAULT_CONFIG = {
    "device": "auto",
    "usb": "0416:90a1",
    "write_only": True,
    "refresh_seconds": 1.0,
    "chunk_batch": 1,
    "flush_each_write": True,
    "full_refresh_seconds": 300,
    "display_on_hour": None,
    "display_off_hour": None,
    "off_on_exit": True,
    "font": None,
    "decimals": 1,
    "decimal_comma": True,
    "show_disk_models": False,
    "show_current_value": True,
    "graph": {
        "window_hours": 5,
        "sample_seconds": 30,
        "buckets": 150,
        "tick_minutes": 60,
        "history_file": "/var/lib/aoo-display/history.json",
    },
    "sensors": {
        "sensor_file": None,
        "sensor_file_max_age": 120,
        "prefer_file": None,
        "disk_refresh_seconds": 20,
        "smartctl": True,
        "interface": None,
        "volumes": [],
        "labels": {},
        "hide": [],
        "hdd_order": None,
    },
    "pages": [
        {"type": "overview_temp", "seconds": 5},
        {"type": "detail", "group": "hdd", "seconds": 2},
        {"type": "detail", "group": "nvme", "seconds": 2},
        {"type": "detail", "group": "cpu", "seconds": 2},
        {"type": "detail_pair", "group": "gpu", "seconds": 2},
        {"type": "detail_pair", "group": "ram", "seconds": 2},
        {"type": "area", "metric": "cpu", "seconds": 5},
        {"type": "area", "metric": "gpu", "seconds": 5},
        {"type": "area", "metric": "ram", "seconds": 5},
        {"type": "network", "seconds": 5},
        {"type": "storage", "seconds": 5},
    ],
}


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config(path: str | None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path:
        with open(path) as f:
            raw = json.load(f)
        cfg = deep_merge(cfg, raw)
    return cfg


class Context:
    """Shared state passed to the pages."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.scales = T.build_scales(cfg)
        g = cfg["graph"]
        self.history = History(g.get("history_file"), g.get("window_hours", 5),
                               g.get("sample_seconds", 30))
        self.graph_buckets = int(g.get("buckets", 150))
        self.tick_minutes = int(g.get("tick_minutes", 60))
        self.decimals = int(cfg.get("decimals", 1))
        self.comma = bool(cfg.get("decimal_comma", True))
        self.show_models = bool(cfg.get("show_disk_models", False))
        self.show_current = bool(cfg.get("show_current_value", True))


class Runner:
    def __init__(self, cfg: dict, lcd):
        self.cfg = cfg
        self.lcd = lcd
        self.ctx = Context(cfg)
        self.collector = SensorCollector(cfg.get("sensors", {}))
        self.pages = build_pages(self.ctx, cfg.get("pages", []))
        self.idx = 0
        self.page_started = 0.0
        self.running = True
        self.display_on = True
        self._forced_full = True
        self._last_full = 0.0
        self.full_every = float(cfg.get("full_refresh_seconds", 300) or 0)

    # ------------------------------------------------------------- utilities
    def _in_display_window(self) -> bool:
        on = self.cfg.get("display_on_hour")
        off = self.cfg.get("display_off_hour")
        if on is None or off is None:
            return True
        h = time.localtime().tm_hour
        return on <= h < off if on <= off else (h >= on or h < off)

    def _next_page(self, snap):
        n = len(self.pages)
        for step in range(1, n + 1):
            p = self.pages[(self.idx + step) % n]
            if p.available(snap):
                self.idx = (self.idx + step) % n
                return p
        return None

    def stop(self, *_):
        self.running = False

    # ------------------------------------------------------------------ loop
    def run(self):
        refresh = float(self.cfg.get("refresh_seconds", 1.0))
        snap = self.collector.read()
        time.sleep(0.4)                      # second sample for the CPU percentages
        snap = self.collector.read()

        current = None
        for p in self.pages:
            if p.available(snap):
                current = p
                self.idx = self.pages.index(p)
                break
        self.page_started = time.monotonic()

        while self.running:
            t0 = time.monotonic()
            snap = self.collector.read()
            self.ctx.history.maybe_add({
                "cpu": snap.cpu_usage, "gpu": snap.gpu_usage, "ram": snap.ram_usage,
            }, snap.ts)

            if not self._in_display_window():
                if self.display_on:
                    log.info("outside the scheduled hours: display off")
                    self.lcd.off()
                    self.display_on = False
                    self._forced_full = True
                time.sleep(min(30.0, max(1.0, refresh)))
                continue
            if not self.display_on:
                self.lcd.on()
                self.display_on = True

            if current is None or t0 - self.page_started >= current.seconds:
                nxt = self._next_page(snap)
                if nxt is not None and nxt is not current:
                    current = nxt
                self.page_started = t0

            if current is None:
                time.sleep(refresh)
                continue

            try:
                # every now and then a full frame: if the display framebuffer
                # goes out of sync (another process, USB glitch) it realigns
                full = self._forced_full or (
                    self.full_every > 0 and t0 - self._last_full >= self.full_every)
                frame = current.render(snap).finish()
                self.lcd.show(frame, full=full)
                if full:
                    self._last_full = t0
                self._forced_full = False
            except Exception:
                log.exception("rendering error in page %s", current.kind)

            dt = time.monotonic() - t0
            if dt < refresh:
                time.sleep(refresh - dt)

        self.ctx.history.save(force=True)
        if self.cfg.get("off_on_exit", True):
            try:
                self.lcd.off()
            except Exception:
                pass
        self.lcd.close()
        log.info("terminated")


# ------------------------------------------------------------------- previews
def render_previews(cfg: dict, out_dir: str, fake: bool = False):
    from .preview import fake_snapshot, fake_history

    os.makedirs(out_dir, exist_ok=True)
    ctx = Context(cfg)
    if fake:
        fake_history(ctx.history)
    collector = SensorCollector(cfg.get("sensors", {}))
    snap = fake_snapshot() if fake else (collector.read() or None)
    if not fake:
        time.sleep(0.5)
        snap = collector.read()
    pages = build_pages(ctx, cfg.get("pages", []))
    made = []
    for i, p in enumerate(pages, 1):
        if not p.available(snap):
            log.info("page %s skipped (data not available)", p.kind)
            continue
        tag = p.opts.get("group") or p.opts.get("metric") or ""
        name = f"{i:02d}_{p.kind}{'_' + str(tag) if tag else ''}.png"
        path = os.path.join(out_dir, name)
        p.render(snap).finish().save(path)
        made.append(path)
    return made


# ------------------------------------------------------------- transport test
def test_pattern(lcd) -> int:
    """Send solid-colour screens and a test one: isolates transport from the app."""
    from PIL import Image, ImageDraw
    from . import theme as T

    lcd.on()
    frames = [("red", (200, 30, 20)), ("green", (30, 170, 60)), ("blue", (20, 60, 200))]
    for name, color in frames:
        img = Image.new("RGB", (960, 376), color)
        t0 = time.monotonic()
        n = lcd.show(img, full=True)
        print(f"  {name:<8} {n:>6} chunk  {(time.monotonic() - t0) * 1000:6.0f} ms")
        time.sleep(1.2)

    img = Image.new("RGB", (960, 376), (0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in range(12):                       # colour bars to spot possible glitches
        c = T.Scale(T.DEFAULT_SCALES["load"]).color(i / 11 * 100)
        d.rectangle([i * 80, 300, i * 80 + 78, 360], fill=c)
    d.text((480, 150), "AOO-DISPLAY OK", font=T.font(72), fill=(255, 255, 255), anchor="mm")
    t0 = time.monotonic()
    n = lcd.show(img, full=True)
    print(f"  pattern  {n:>6} chunk  {(time.monotonic() - t0) * 1000:6.0f} ms")

    # partial update: only one strip changes
    d.rectangle([0, 40, 960, 110], fill=(255, 255, 255))
    d.text((480, 75), "PARTIAL UPDATE", font=T.font(56), fill=(0, 0, 0), anchor="mm")
    time.sleep(1.2)
    t0 = time.monotonic()
    n = lcd.show(img)
    print(f"  partial  {n:>6} chunk  {(time.monotonic() - t0) * 1000:6.0f} ms")
    print("\nIf you saw the three colours, the text and then the white strip, "
          "the transport works.")
    lcd.close()
    return 0


# ------------------------------------------------------------------------ CLI
def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="aoo-display",
        description="Graphical dashboard for the AOOSTAR WTR MAX display")
    ap.add_argument("-c", "--config", help="JSON configuration file")
    ap.add_argument("-d", "--device", help="serial device (default: auto)")
    ap.add_argument("--simulate", action="store_true",
                    help="does not use the serial port: saves the frames in ./out")
    ap.add_argument("--preview", metavar="DIR", nargs="?", const="./preview",
                    help="generate a PNG for each page and exit")
    ap.add_argument("--fake", action="store_true",
                    help="with --preview: use sample data instead of the real sensors")
    ap.add_argument("--diagnose", action="store_true",
                    help="print the detected sensors and exit")
    ap.add_argument("--test-pattern", action="store_true",
                    help="send a few test screens and measure the timings")
    ap.add_argument("--batch", type=int, default=None,
                    help="chunks per serial write (1 = like asterctl, default)")
    ap.add_argument("--off", action="store_true", help="turn off the display and exit")
    ap.add_argument("--on", action="store_true", help="turn on the display and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")

    cfg = load_config(args.config)
    if args.device:
        cfg["device"] = args.device
    T.set_font(cfg.get("font"))

    if args.diagnose:
        from .diagnose import run as diag
        return diag(cfg)

    if args.preview:
        files = render_previews(cfg, args.preview, fake=args.fake)
        for f in files:
            print(f)
        return 0

    if args.simulate:
        from .lcd import NullLcd
        lcd = NullLcd()
    else:
        from .lcd import AoostarLcd
        lcd = AoostarLcd(cfg.get("device", "auto"), write_only=cfg.get("write_only", True),
                         usb=cfg.get("usb"),
                         batch=args.batch or cfg.get("chunk_batch", 1),
                         flush_each=cfg.get("flush_each_write", True))

    if args.test_pattern:
        return test_pattern(lcd)

    if args.off:
        lcd.off()
        lcd.close()
        return 0
    if args.on:
        lcd.on()
        lcd.close()
        return 0

    runner = Runner(cfg, lcd)
    signal.signal(signal.SIGTERM, runner.stop)
    signal.signal(signal.SIGINT, runner.stop)
    lcd.on()
    runner.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
