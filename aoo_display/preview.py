"""Sample data to generate the previews without hardware."""

from __future__ import annotations

import math
import time

from .sensors import Item, Snapshot


def fake_snapshot() -> Snapshot:
    s = Snapshot(ts=time.time())
    s.cpu_temp = 94.1
    s.cpu_usage = 63.0
    s.gpu_temp = 77.3
    s.gpu_usage = 41.0
    s.ram_temp = 43.2
    s.ram_usage = 58.0
    s.ram_used_gb = 37.1
    s.ram_total_gb = 64.0
    s.hdd = [
        Item("sda", "HDD1", 52.7, "TOSHIBA MG07ACA14TE"),
        Item("sdb", "HDD2", 43.2, "TOSHIBA MG07ACA14TE"),
        Item("sdc", "HDD3", 94.1, "WDC WD140EDGZ"),
        Item("sdd", "HDD4", 77.3, "WDC WD140EDGZ"),
    ]
    s.nvme = [
        Item("nvme0", "NVMe1", 43.2, "Samsung SSD 990 PRO 2TB"),
        Item("nvme1", "NVMe2", 61.4, "SPCC M.2 PCIe SSD"),
    ]
    s.cpu_cores_temp = [Item(f"core{i}", f"C{i}", 62 + (i * 7) % 33) for i in range(8)]
    s.cpu_cores_usage = [Item(f"cpu{i}", f"C{i}", (i * 13) % 100) for i in range(8)]
    s.volumes = [
        {"label": "root", "mount": "/", "pct": 34.0, "used_h": "68.2 GB",
         "total_h": "200.0 GB", "used": 0, "total": 0},
        {"label": "tank", "mount": "/tank", "pct": 78.5, "used_h": "31.4 TB",
         "total_h": "40.0 TB", "used": 0, "total": 0},
        {"label": "backup", "mount": "/backup", "pct": 92.0, "used_h": "3.7 TB",
         "total_h": "4.0 TB", "used": 0, "total": 0},
    ]
    s.net = {"iface": "enp1s0", "ip": "192.168.1.10", "rx": 11.4e6, "tx": 2.1e6,
             "rx_total": 4.2e11, "tx_total": 8.9e10}
    s.host = {"hostname": "wtr-max", "uptime": "12d 04:31", "load": (1.44, 1.54, 1.34)}
    return s


def fake_history(hist) -> None:
    """Fills the history with 5 hours of plausible trend."""
    now = time.time()
    n = int(hist.window / hist.interval)
    for i in range(n):
        ts = now - hist.window + i * hist.interval
        x = i / max(1, n - 1)
        cpu = 30 + 28 * math.sin(x * 3.1) + 10 * math.sin(x * 17) + 6 * math.sin(x * 41)
        gpu = 18 + 22 * math.sin(x * 2.2 + 1.0) + 8 * math.sin(x * 11)
        ram = 46 + 9 * math.sin(x * 1.4) + 3 * math.sin(x * 23)
        hist.data["cpu"].append([ts, max(2, min(99, cpu))])
        hist.data["gpu"].append([ts, max(2, min(99, gpu))])
        hist.data["ram"].append([ts, max(2, min(99, ram))])
    hist._last_sample = now
