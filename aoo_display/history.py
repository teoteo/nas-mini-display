"""Value history for the area charts (sliding window, persisted on disk)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time

log = logging.getLogger(__name__)


class History:
    def __init__(self, path: str | None = None, window_hours: float = 5.0,
                 sample_seconds: float = 30.0, metrics=("cpu", "gpu", "ram")):
        self.path = path
        self.window = window_hours * 3600
        self.interval = sample_seconds
        self.metrics = list(metrics)
        self.data: dict[str, list[list[float]]] = {m: [] for m in self.metrics}
        self._last_sample = 0.0
        self._last_save = 0.0
        self.load()

    # ------------------------------------------------------------------ I/O
    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                raw = json.load(f)
            cutoff = time.time() - self.window
            for m in self.metrics:
                self.data[m] = [[float(t), (None if v is None else float(v))]
                                for t, v in raw.get(m, []) if float(t) >= cutoff]
            log.info("history loaded: %s",
                     {m: len(v) for m, v in self.data.items()})
        except Exception as e:
            log.warning("history not readable (%s), starting from scratch", e)

    def save(self, force: bool = False) -> None:
        if not self.path:
            return
        now = time.time()
        if not force and now - self._last_save < 60:
            return
        self._last_save = now
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            d = os.path.dirname(self.path) or "."
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".hist", suffix=".json")
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, separators=(",", ":"))
            os.replace(tmp, self.path)
        except Exception as e:
            log.warning("history save failed: %s", e)

    # -------------------------------------------------------------- samples
    def maybe_add(self, values: dict[str, float | None], ts: float | None = None) -> bool:
        ts = ts or time.time()
        if ts - self._last_sample < self.interval:
            return False
        self._last_sample = ts
        cutoff = ts - self.window
        for m in self.metrics:
            arr = self.data.setdefault(m, [])
            arr.append([ts, values.get(m)])
            if arr and arr[0][0] < cutoff:
                self.data[m] = [p for p in arr if p[0] >= cutoff]
        self.save()
        return True

    # ----------------------------------------------------------------- read
    def series(self, metric: str, buckets: int = 150, now: float | None = None):
        """Average per bucket over the window; None where there are no samples."""
        now = now or time.time()
        start = now - self.window
        acc = [[0.0, 0] for _ in range(buckets)]
        for ts, v in self.data.get(metric, []):
            if v is None or ts < start:
                continue
            i = int((ts - start) / self.window * buckets)
            i = max(0, min(buckets - 1, i))
            acc[i][0] += v
            acc[i][1] += 1
        return [(s / c if c else None) for s, c in acc]

    def last(self, metric: str):
        arr = [v for _, v in self.data.get(metric, []) if v is not None]
        return arr[-1] if arr else None

    def coverage(self, metric: str) -> float:
        """Fraction of the window actually covered by data (0..1)."""
        arr = [t for t, v in self.data.get(metric, []) if v is not None]
        if len(arr) < 2:
            return 0.0
        return min(1.0, (arr[-1] - arr[0]) / self.window)

    # ----------------------------------------------------------- axis labels
    def xlabels(self, now: float | None = None, tick_minutes: int = 60,
                fmt: str = "%H:%M", now_text: str = "Now"):
        """Labels (fraction 0..1, text) on round hours + 'Now' on the right."""
        now = now or time.time()
        start = now - self.window
        step = tick_minutes * 60
        first = (int(start) // step + 1) * step
        out = []
        t = first
        while t < now - step * 0.35:
            out.append(((t - start) / self.window, time.strftime(fmt, time.localtime(t))))
            t += step
        out.append((1.0, now_text))
        return out
