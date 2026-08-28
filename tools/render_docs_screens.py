#!/usr/bin/env python3
"""Render the example screens used in the documentation.

The sensor values are real readings taken from an AOOSTAR WTR MAX (4 SATA drives,
3 NVMe, Ryzen + Radeon iGPU, 128 GB) and from its Proxmox host through the API.
Only the multi-hour history behind the area charts is synthesised: a screenshot is
a single moment in time, so there is no other way to show a five-hour chart.

Usage:  python3 tools/render_docs_screens.py [output-dir]
"""

from __future__ import annotations

import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from aoo_display.app import Context, load_config          # noqa: E402
from aoo_display.pages import build_pages                 # noqa: E402
from aoo_display.sensors import Item, Snapshot            # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else "docs/screens"

CONFIG = {
    "decimals": 1,
    "decimal_comma": True,
    "graph": {"window_hours": 5, "sample_seconds": 30, "buckets": 150,
              "tick_minutes": 60, "history_file": None},
    "pages": [
        {"type": "overview_temp", "seconds": 5},
        {"type": "detail", "group": "hdd", "seconds": 2},
        {"type": "detail", "group": "nvme", "seconds": 2},
        {"type": "detail_pair", "group": "cpu", "seconds": 2},
        {"type": "detail_pair", "group": "gpu", "seconds": 2},
        {"type": "detail_pair", "group": "ram", "seconds": 2},
        {"type": "area", "metric": "cpu", "seconds": 5},
        {"type": "area", "metric": "gpu", "seconds": 5},
        {"type": "area", "metric": "ram", "seconds": 5},
        {"type": "network", "seconds": 5, "link_mbit": 10000},
        {"type": "storage", "seconds": 5},
    ],
}

NAMES = {
    "overview_temp": "01-overview-temperatures",
    "detail:hdd": "02-detail-hdd",
    "detail:nvme": "03-detail-nvme",
    "detail_pair:cpu": "04-detail-cpu",
    "detail_pair:gpu": "05-detail-gpu",
    "detail_pair:ram": "06-detail-ram",
    "area:cpu": "07-chart-cpu",
    "area:gpu": "08-chart-gpu",
    "area:ram": "09-chart-ram",
    "network": "10-network",
    "storage": "11-storage",
}


def snapshot() -> Snapshot:
    s = Snapshot(ts=time.time())
    s.cpu_temp, s.cpu_usage = 57.1, 3.1            # k10temp Tctl, host load
    s.gpu_temp, s.gpu_usage = 48.0, 0.0            # Radeon iGPU, idle
    s.ram_temp, s.ram_usage = 49.5, 60.7           # spd5118, host memory
    s.ram_used_gb, s.ram_total_gb = 76.5, 126.0
    s.hdd = [Item("sda", "HDD1", 45.0), Item("sdb", "HDD2", 46.0),
             Item("sdc", "HDD3", 46.0), Item("sdd", "HDD4", 46.0)]
    s.nvme = [Item("nvme0", "NVMe1", 38.9), Item("nvme1", "NVMe2", 42.9),
              Item("nvme2", "NVMe3", 39.9)]
    s.volumes = [
        {"label": "Shared", "mount": "SharedStorage", "pct": 83.7,
         "used_h": "19.0 TB", "total_h": "22.7 TB", "used": 0, "total": 0},
        {"label": "NVMe 2T", "mount": "NVMeSamsung2TB", "pct": 63.7,
         "used_h": "1.1 TB", "total_h": "1.8 TB", "used": 0, "total": 0},
        {"label": "HDDBig", "mount": "HDDBig", "pct": 50.2,
         "used_h": "18.5 TB", "total_h": "36.9 TB", "used": 0, "total": 0},
        {"label": "pve-root", "mount": "local", "pct": 24.7,
         "used_h": "23.2 GB", "total_h": "93.9 GB", "used": 0, "total": 0},
        {"label": "Backup", "mount": "ProxmoxBackup", "pct": 22.6,
         "used_h": "2.9 TB", "total_h": "12.6 TB", "used": 0, "total": 0},
        {"label": "PBS", "mount": "PBS", "pct": 22.0,
         "used_h": "2.6 TB", "total_h": "11.6 TB", "used": 0, "total": 0},
        {"label": "local-lvm", "mount": "local-lvm", "pct": 3.5,
         "used_h": "11.8 GB", "total_h": "337.9 GB", "used": 0, "total": 0},
    ]
    s.net = {"iface": "vmbr0", "ip": "192.168.1.10", "rx": 21.4e6, "tx": 2.8e6,
             "rx_total": None, "tx_total": None}
    s.host = {"hostname": "proxmox", "uptime": "10d 10:39", "load": (0.94, 1.02, 1.11)}
    return s


def history(hist) -> None:
    """A plausible afternoon on a home NAS: idle, a backup window, some streaming."""
    now = time.time()
    n = int(hist.window / hist.interval)
    for i in range(n):
        ts = now - hist.window + i * hist.interval
        x = i / max(1, n - 1)
        backup = 55 * math.exp(-(((x - 0.42) / 0.09) ** 2))      # backup job
        stream = 12 * math.exp(-(((x - 0.78) / 0.14) ** 2))      # transcoding
        cpu = 4 + backup + stream + 3 * math.sin(x * 37)
        gpu = 1 + 26 * math.exp(-(((x - 0.78) / 0.10) ** 2)) + 1.5 * math.sin(x * 23)
        ram = 52 + 9 * math.exp(-(((x - 0.45) / 0.13) ** 2)) + 2 * math.sin(x * 11)
        hist.data["cpu"].append([ts, max(1, min(99, cpu))])
        hist.data["gpu"].append([ts, max(0, min(99, gpu))])
        hist.data["ram"].append([ts, max(1, min(99, ram))])
    hist._last_sample = now


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    cfg = load_config(None)
    cfg.update(CONFIG)
    ctx = Context(cfg)
    history(ctx.history)
    snap = snapshot()
    for page in build_pages(ctx, cfg["pages"]):
        key = page.kind + (f":{page.opts['group']}" if page.opts.get("group") else "")
        key = key + (f":{page.opts['metric']}" if page.opts.get("metric") else "")
        name = NAMES.get(key, key.replace(":", "-"))
        path = os.path.join(OUT, f"{name}.png")
        page.render(snap).finish().save(path)
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
