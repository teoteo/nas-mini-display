"""
Collection of sensor values.

Three sources, combined automatically (the first one providing a value wins):

1. native read from /sys and /proc (hwmon: coretemp/k10temp, amdgpu, nvme, drivetemp, spd5118)
2. sensor file produced by `aster-sysinfo --out ...` (useful if asterctl runs in an
   LXC container and aster-sysinfo runs on the Proxmox host, where all disks are visible)
3. smartctl (requires passwordless sudo) for the disks not exposed by drivetemp

Every read returns a `Snapshot`.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

HWMON = "/sys/class/hwmon"


# --------------------------------------------------------------------------- model


@dataclass
class Item:
    """A measured entry: a disk, a core, the GPU..."""
    key: str                    # stable identifier, e.g. "hdd1"
    label: str                  # display label, e.g. "HDD1"
    value: float | None = None  # main value (temperature or percentage)
    detail: str = ""            # optional secondary line (model, size...)


@dataclass
class Snapshot:
    ts: float = 0.0
    cpu_temp: float | None = None
    cpu_usage: float | None = None
    cpu_cores_temp: list[Item] = field(default_factory=list)
    cpu_cores_usage: list[Item] = field(default_factory=list)
    gpu_temp: float | None = None
    gpu_usage: float | None = None
    ram_temp: float | None = None
    ram_usage: float | None = None
    ram_used_gb: float | None = None
    ram_total_gb: float | None = None
    hdd: list[Item] = field(default_factory=list)
    nvme: list[Item] = field(default_factory=list)
    volumes: list[dict] = field(default_factory=list)
    net: dict = field(default_factory=dict)
    host: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- helper


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _read_float(path: str, scale: float = 1.0) -> float | None:
    v = _read(path)
    try:
        return float(v) * scale
    except (TypeError, ValueError):
        return None


def _hwmon_chips() -> list[tuple[str, str]]:
    out = []
    for d in sorted(glob.glob(os.path.join(HWMON, "hwmon*"))):
        name = _read(os.path.join(d, "name")) or ""
        out.append((d, name))
    return out


def _hwmon_temps(chip_dir: str) -> dict[str, float]:
    """{label: degrees} for one hwmon chip."""
    res = {}
    for inp in sorted(glob.glob(os.path.join(chip_dir, "temp*_input"))):
        base = inp[:-6]
        label = _read(base + "_label") or os.path.basename(base)
        val = _read_float(inp, 0.001)
        if val is not None and -50 < val < 200:
            res[label] = round(val, 1)
    return res


def _norm(s: str) -> str:
    """Tolerant comparison between models: "TOSHIBA_MG07ACA1" == "TOSHIBA MG07ACA1"."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _natural(s: str):
    """Natural ordering: cpu2 before cpu10."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _pretty_size(nbytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if nbytes < 1024 or unit == "TB":
            return f"{nbytes:.0f} {unit}" if unit in ("B", "KB") else f"{nbytes:.1f} {unit}"
        nbytes /= 1024
    return ""


# --------------------------------------------------------------------------- collector


class SensorCollector:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self._cpu_prev: tuple | None = None
        self._core_prev: dict[str, tuple] = {}
        self._net_prev: tuple[float, dict] | None = None
        self._smart_cache: dict[str, tuple[float, float]] = {}
        self._disk_cache: tuple[float, list[Item], list[Item]] | None = None
        self.disk_interval = float(self.cfg.get("disk_refresh_seconds", 20))

        self.pve = None
        pcfg = self.cfg.get("proxmox") or {}
        if pcfg.get("enabled"):
            from .pve import PveClient

            self.pve = PveClient(pcfg)
            self.pve.start()

    # ------------------------------------------------------------------ CPU
    def _cpu_temp(self) -> float | None:
        prefer = ["Package id 0", "Tctl", "Tdie", "Composite", "CPU"]
        for d, name in _hwmon_chips():
            if name in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz"):
                temps = _hwmon_temps(d)
                for p in prefer:
                    if p in temps:
                        return temps[p]
                cores = [v for k, v in temps.items() if k.lower().startswith("core")]
                if cores:
                    return max(cores)
                if temps:
                    return max(temps.values())
        return None

    def _cpu_cores_temp(self) -> list[Item]:
        out = []
        for d, name in _hwmon_chips():
            if name in ("coretemp", "k10temp", "zenpower"):
                for label, val in sorted(_hwmon_temps(d).items()):
                    m = re.match(r"Core\s+(\d+)", label)
                    if m:
                        n = int(m.group(1))
                        out.append(Item(f"core{n}", f"C{n}", val))
                    elif label.startswith("Tccd"):
                        out.append(Item(label.lower(), label.replace("Tccd", "CCD"), val))
        out.sort(key=lambda i: i.key)
        return out

    def _cpu_usage(self) -> tuple[float | None, list[Item]]:
        try:
            with open("/proc/stat") as f:
                lines = f.readlines()
        except OSError:
            return None, []

        def parse(line):
            p = [float(x) for x in line.split()[1:]]
            idle = p[3] + (p[4] if len(p) > 4 else 0)
            return sum(p), idle

        total_now = None
        cores: list[Item] = []
        for line in lines:
            if not line.startswith("cpu"):
                break
            name = line.split()[0]
            tot, idle = parse(line)
            if name == "cpu":
                if self._cpu_prev:
                    dt, di = tot - self._cpu_prev[0], idle - self._cpu_prev[1]
                    total_now = max(0.0, min(100.0, (1 - di / dt) * 100)) if dt > 0 else None
                self._cpu_prev = (tot, idle)
            else:
                prev = self._core_prev.get(name)
                if prev:
                    dt, di = tot - prev[0], idle - prev[1]
                    pct = max(0.0, min(100.0, (1 - di / dt) * 100)) if dt > 0 else 0.0
                    n = name[3:]
                    cores.append(Item(f"cpu{n}", f"C{n}", round(pct, 1)))
                self._core_prev[name] = (tot, idle)
        return total_now, cores

    # ------------------------------------------------------------------ GPU
    def _gpu(self) -> tuple[float | None, float | None]:
        temp = None
        for d, name in _hwmon_chips():
            if name in ("amdgpu", "radeon", "nouveau", "i915"):
                temps = _hwmon_temps(d)
                for p in ("edge", "junction", "GPU", "temp1"):
                    if p in temps:
                        temp = temps[p]
                        break
                if temp is None and temps:
                    temp = max(temps.values())
                break
        usage = None
        for p in glob.glob("/sys/class/drm/card*/device/gpu_busy_percent"):
            usage = _read_float(p)
            if usage is not None:
                break
        if usage is None and shutil.which("nvidia-smi"):
            try:
                r = subprocess.run(
                    ["nvidia-smi", "--query-gpu=temperature.gpu,utilization.gpu",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=4)
                t, u = r.stdout.strip().split("\n")[0].split(",")
                temp = temp if temp is not None else float(t)
                usage = float(u)
            except Exception:
                pass
        return temp, usage

    # ------------------------------------------------------------------ RAM
    def _ram(self) -> tuple[float | None, float | None, float | None, float | None]:
        temp = None
        for d, name in _hwmon_chips():
            if name in ("spd5118", "jc42", "memory"):
                t = _hwmon_temps(d)
                if t:
                    temp = max(t.values())
                    break
        info = {}
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    k, _, v = line.partition(":")
                    info[k] = float(v.strip().split()[0]) * 1024
        except OSError:
            return temp, None, None, None
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        used = total - avail
        pct = (used / total * 100) if total else None
        GB = 1024 ** 3
        return temp, (round(pct, 1) if pct is not None else None), used / GB, total / GB

    # ---------------------------------------------------------------- disks
    def _disks_native(self) -> tuple[list[Item], list[Item]]:
        hdd: list[Item] = []
        nvme: list[Item] = []

        for d, name in _hwmon_chips():
            dev_link = os.path.join(d, "device")
            if name == "drivetemp":
                temps = _hwmon_temps(d)
                val = temps.get("temp1") or (max(temps.values()) if temps else None)
                blk, model = self._block_of(dev_link)
                hdd.append(Item(blk or f"sd{len(hdd)}", "", val, model))
            elif name == "nvme":
                temps = _hwmon_temps(d)
                val = temps.get("Composite") or (max(temps.values()) if temps else None)
                ctrl = ""
                model = ""
                try:
                    real = os.path.realpath(dev_link)
                    m = re.search(r"(nvme\d+)", real)
                    if m:
                        ctrl = m.group(1)
                        model = (_read(f"/sys/class/nvme/{ctrl}/model") or "").strip()
                except OSError:
                    pass
                nvme.append(Item(ctrl or f"nvme{len(nvme)}", "", val, model))

        # SATA disks without drivetemp: smartctl fallback
        # (devices in "hide" are not queried: querying a USB disk or one in
        #  standby may wake it up needlessly)
        if self.cfg.get("smartctl", True):
            known = {i.key for i in hdd} | set(self.cfg.get("hide", []))
            for blk in sorted(os.path.basename(p) for p in glob.glob("/sys/block/sd*")):
                if blk in known:
                    continue
                t = self._smartctl_temp(f"/dev/{blk}")
                if t is not None:
                    model = (_read(f"/sys/block/{blk}/device/model") or "").strip()
                    hdd.append(Item(blk, "", t, model))

        hdd.sort(key=lambda i: i.key)
        nvme.sort(key=lambda i: i.key)
        return hdd, nvme

    @staticmethod
    def _block_of(dev_link: str) -> tuple[str | None, str]:
        try:
            real = os.path.realpath(dev_link)
        except OSError:
            return None, ""
        blocks = glob.glob(os.path.join(real, "block", "*"))
        if not blocks:
            m = re.search(r"/block/(\w+)", real)
            if not m:
                return None, ""
            blk = m.group(1)
        else:
            blk = os.path.basename(blocks[0])
        model = (_read(f"/sys/block/{blk}/device/model") or "").strip()
        return blk, model

    def _smartctl_temp(self, dev: str) -> float | None:
        now = time.monotonic()
        cached = self._smart_cache.get(dev)
        if cached and now - cached[0] < max(30.0, self.disk_interval):
            return cached[1]
        if not shutil.which("smartctl"):
            return None
        cmd = ["smartctl", "-A", "-j", "-n", "standby", dev]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n"] + cmd
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            data = json.loads(r.stdout or "{}")
            t = (data.get("temperature") or {}).get("current")
            if t is not None:
                self._smart_cache[dev] = (now, float(t))
                return float(t)
        except Exception as e:  # pragma: no cover
            log.debug("smartctl %s: %s", dev, e)
        return None

    # ---------------------------------------------------------- sensor file
    def _sensor_file(self) -> dict[str, str]:
        path = self.cfg.get("sensor_file")
        if not path or not os.path.exists(path):
            return {}
        max_age = float(self.cfg.get("sensor_file_max_age", 60))
        try:
            if max_age and time.time() - os.path.getmtime(path) > max_age:
                log.warning("sensor file %s stale, ignored", path)
                return {}
            data = {}
            with open(path) as f:
                for line in f:
                    k, _, v = line.partition(":")
                    if k:
                        data[k.strip()] = v.strip()
            return data
        except OSError:
            return {}

    @staticmethod
    def _fnum(d: dict, key: str) -> float | None:
        v = d.get(key)
        if v is None:
            return None
        m = re.match(r"[-+]?\d*\.?\d+", str(v))
        return float(m.group()) if m else None

    @classmethod
    def _bytes(cls, d: dict, key_bytes: str, key_human: str) -> float | None:
        """Prefers the key in bytes; otherwise parses "29.56 MB"."""
        v = cls._fnum(d, key_bytes)
        if v is not None:
            return v
        raw = d.get(key_human)
        if not raw:
            return None
        n = cls._fnum({"x": raw}, "x")
        if n is None:
            return None
        mult = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}
        unit = str(raw).split()[-1].upper()
        return n * mult.get(unit, 1)

    #: fields that `prefer_file` can pull from the file instead of the local read
    PREFER_FIELDS = ("cpu_temp", "gpu_temp", "ram_temp", "cpu_usage", "ram_usage",
                     "gpu_usage", "ram_bytes", "cores", "hostname", "disks")

    def _prefer_set(self) -> set:
        p = self.cfg.get("prefer_file")
        if p is True:
            return set(self.PREFER_FIELDS)
        if not p:
            return set()                     # None/False: the file only fills the gaps
        return set(p)                        # list: only the listed fields

    def _merge_sensor_file(self, snap: Snapshot, data: dict) -> None:
        """Merges the values from the sensor file.

        With `prefer_file` (default: active when the file is configured) the values from
        the file win over the local ones: this is the case of aster-sysinfo running on the
        HOST while aoo-display runs in a container, where CPU and RAM read locally
        would be the container's and not the NAS's.
        """
        if not data:
            return
        prefer = self._prefer_set()

        def take(current, key, field):
            v = self._fnum(data, key)
            if v is None:
                return current
            return v if (field in prefer or current is None) else current

        snap.cpu_temp = take(snap.cpu_temp, "temperature_cpu", "cpu_temp")
        snap.gpu_temp = take(snap.gpu_temp, "temperature_gpu", "gpu_temp")
        snap.ram_temp = take(snap.ram_temp, "temperature_memory", "ram_temp")
        snap.cpu_usage = take(snap.cpu_usage, "cpu_usage_percent", "cpu_usage")
        snap.ram_usage = take(snap.ram_usage, "mem_usage_percent", "ram_usage")
        snap.gpu_usage = take(snap.gpu_usage, "gpu_usage_percent", "gpu_usage")

        if "ram_bytes" in prefer:
            gb = 1024 ** 3
            used = self._bytes(data, "mem_used_bytes", "mem_used")
            total = self._bytes(data, "mem_total_bytes", "mem_total")
            if used is not None:
                snap.ram_used_gb = used / gb
            if total is not None:
                snap.ram_total_gb = total / gb
            cores = []
            for k in sorted(data, key=_natural):
                m = re.match(r"^cpu_cpu(\d+)_usage$", k)
                if m:
                    cores.append(Item(f"cpu{m.group(1)}", f"C{m.group(1)}",
                                      self._fnum(data, k)))
        if "cores" in prefer:
            cores = []
            for k in sorted(data, key=_natural):
                m = re.match(r"^cpu_cpu(\d+)_usage$", k)
                if m:
                    cores.append(Item(f"cpu{m.group(1)}", f"C{m.group(1)}",
                                      self._fnum(data, k)))
            if cores:
                snap.cpu_cores_usage = cores

        if "hostname" in prefer and data.get("system_hostname"):
            snap.host["hostname"] = data["system_hostname"]

        # Disks from the file are added only if we see none locally:
        # aster-sysinfo indexes by model, so several identical disks
        # collapse into a single entry, while local reads are per device.
        if snap.hdd and "disks" not in prefer:
            pass
        else:
            have = {_norm(i.detail) for i in snap.hdd} | {_norm(i.key) for i in snap.hdd}
            for k in sorted(data):
                m = re.match(r"^temperature_drivetemp_(.+)$", k)
                if m and not k.endswith("#unit") and _norm(m.group(1)) not in have:
                    key = m.group(1)
                    have.add(_norm(key))
                    snap.hdd.append(Item(key, "", self._fnum(data, k), key.replace("_", " ")))

        if not snap.nvme or "disks" in prefer:
            have_n = {_norm(i.detail) for i in snap.nvme}
            for k in sorted(data):
                m = re.match(r"^temperature_nvme_Composite_(.+)$", k)
                if m and not k.endswith("#unit") and _norm(m.group(1)) not in have_n:
                    model = m.group(1).replace("_", " ")
                    have_n.add(_norm(model))
                    snap.nvme.append(Item(model, "", self._fnum(data, k), model))

    # -------------------------------------------------------------- volumes
    def _volumes_from_file(self) -> list[dict]:
        """Volumes collected elsewhere (typically on the Proxmox host) via aoo-volumes.sh.

        Format: JSON list of {label, used, total} in bytes, or {label, pct}.
        """
        path = self.cfg.get("volumes_file")
        if not path or not os.path.exists(path):
            return []
        max_age = float(self.cfg.get("volumes_file_max_age", 300))
        try:
            if max_age and time.time() - os.path.getmtime(path) > max_age:
                log.warning("volumes file %s stale, ignored", path)
                return []
            with open(path) as f:
                raw = json.load(f)
        except Exception as e:
            log.warning("volumes file not readable: %s", e)
            return []

        out = []
        for v in raw if isinstance(raw, list) else []:
            try:
                used = float(v.get("used", 0) or 0)
                total = float(v.get("total", 0) or 0)
                pct = float(v["pct"]) if v.get("pct") is not None else (
                    used / total * 100 if total else 0.0)
                out.append({
                    "label": str(v.get("label") or v.get("mount") or "?"),
                    "mount": v.get("mount", ""),
                    "used": used, "total": total, "pct": max(0.0, min(100.0, pct)),
                    "used_h": _pretty_size(used) if used else "",
                    "total_h": _pretty_size(total) if total else "",
                })
            except (TypeError, ValueError):
                continue
        return out

    def _volumes(self) -> list[dict]:
        out = self._volumes_from_file()
        for entry in self.cfg.get("volumes", []):
            mount = entry.get("mount") if isinstance(entry, dict) else entry
            label = entry.get("label") if isinstance(entry, dict) else None
            try:
                st = os.statvfs(mount)
            except OSError:
                continue
            total = st.f_blocks * st.f_frsize
            free = st.f_bavail * st.f_frsize
            used = total - free
            out.append({
                "label": label or os.path.basename(mount.rstrip("/")) or mount,
                "mount": mount,
                "used": used, "total": total,
                "pct": (used / total * 100) if total else 0.0,
                "used_h": _pretty_size(used), "total_h": _pretty_size(total),
            })
        return out

    # --------------------------------------------------------------- network
    def _net(self) -> dict:
        want = self.cfg.get("interface")
        stats = {}
        try:
            with open("/proc/net/dev") as f:
                for line in f.readlines()[2:]:
                    name, _, rest = line.partition(":")
                    name = name.strip()
                    if name == "lo" or name.startswith(("veth", "docker", "br-")):
                        continue
                    p = rest.split()
                    stats[name] = (float(p[0]), float(p[8]))
        except OSError:
            return {}
        if not stats:
            return {}
        iface = want if want in stats else max(stats, key=lambda k: stats[k][0] + stats[k][1])
        now = time.monotonic()
        rx_rate = tx_rate = 0.0
        if self._net_prev and iface in self._net_prev[1]:
            dt = now - self._net_prev[0]
            if dt > 0:
                prx, ptx = self._net_prev[1][iface]
                rx_rate = max(0.0, (stats[iface][0] - prx) / dt)
                tx_rate = max(0.0, (stats[iface][1] - ptx) / dt)
        self._net_prev = (now, stats)
        return {
            "iface": iface, "ip": self._ip_of(iface),
            "rx": rx_rate, "tx": tx_rate,
            "rx_total": stats[iface][0], "tx_total": stats[iface][1],
        }

    @staticmethod
    def _ip_of(iface: str) -> str:
        try:
            r = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", iface],
                               capture_output=True, text=True, timeout=3)
            m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", r.stdout)
            if m:
                return m.group(1)
        except Exception:
            pass
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("1.1.1.1", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "n/a"

    # ------------------------------------------------------------------ host
    @staticmethod
    def _host() -> dict:
        try:
            with open("/proc/uptime") as f:
                up = float(f.read().split()[0])
        except OSError:
            up = 0.0
        try:
            load = os.getloadavg()
        except OSError:
            load = (0, 0, 0)
        d, rem = divmod(int(up), 86400)
        h, rem = divmod(rem, 3600)
        m = rem // 60
        uptime = f"{d}d {h:02d}:{m:02d}" if d else f"{h:02d}:{m:02d}"
        return {"hostname": socket.gethostname(), "uptime": uptime, "load": load}

    # -------------------------------------------------------------------- read
    def read(self) -> Snapshot:
        s = Snapshot(ts=time.time())
        s.cpu_temp = self._cpu_temp()
        s.cpu_cores_temp = self._cpu_cores_temp()
        s.cpu_usage, s.cpu_cores_usage = self._cpu_usage()
        s.gpu_temp, s.gpu_usage = self._gpu()
        s.ram_temp, s.ram_usage, s.ram_used_gb, s.ram_total_gb = self._ram()

        now = time.monotonic()
        if self._disk_cache and now - self._disk_cache[0] < self.disk_interval:
            s.hdd = list(self._disk_cache[1])
            s.nvme = list(self._disk_cache[2])
        else:
            s.hdd, s.nvme = self._disks_native()
            self._disk_cache = (now, list(s.hdd), list(s.nvme))

        s.volumes = self._volumes()
        s.net = self._net()
        s.host = self._host()
        # sensor file and Proxmox API are applied last: they can overwrite
        # the local values, which inside a container are the container's
        self._merge_sensor_file(s, self._sensor_file())
        self._merge_pve(s)
        self._apply_labels(s)
        return s

    # ------------------------------------------------------------- Proxmox
    def _merge_pve(self, snap: Snapshot) -> None:
        if not self.pve:
            return
        d = self.pve.snapshot()
        if not d:
            return
        use = self.pve.use_for
        gb = 1024 ** 3
        if "cpu_usage" in use and d.get("cpu_usage") is not None:
            snap.cpu_usage = d["cpu_usage"]
        if "ram_usage" in use and d.get("ram_usage") is not None:
            snap.ram_usage = d["ram_usage"]
        if "ram_bytes" in use and d.get("ram_total"):
            snap.ram_used_gb = d["ram_used"] / gb
            snap.ram_total_gb = d["ram_total"] / gb
        if "uptime" in use and d.get("uptime_sec"):
            up = int(d["uptime_sec"])
            days, rem = divmod(up, 86400)
            h, rem = divmod(rem, 3600)
            snap.host["uptime"] = (f"{days}d {h:02d}:{rem // 60:02d}" if days
                                   else f"{h:02d}:{rem // 60:02d}")
        if "load" in use and d.get("load"):
            snap.host["load"] = d["load"]
        if "hostname" in use and d.get("hostname"):
            snap.host["hostname"] = d["hostname"]
        if "network" in use and d.get("net"):
            # fully replaces the local network: on the display we want the host,
            # not the container's veth. The API does not expose the totals.
            n = dict(d["net"])
            n.setdefault("iface", "")
            n.setdefault("ip", "n/a")
            n["rx_total"] = n["tx_total"] = None
            if n.get("rx") is None:
                n["rx"] = n["tx"] = 0.0
            snap.net = n
            snap.host["hostname"] = d.get("hostname", snap.host.get("hostname", ""))
        if "volumes" in use and d.get("volumes"):
            known = {v["mount"] for v in snap.volumes}
            for v in d["volumes"]:
                if v["mount"] in known:
                    continue
                snap.volumes.append({**v,
                                     "used_h": _pretty_size(v["used"]),
                                     "total_h": _pretty_size(v["total"])})

    # ----------------------------------------------------------- labels/order
    def _apply_labels(self, s: Snapshot) -> None:
        names = self.cfg.get("labels", {})
        hide = set(self.cfg.get("hide", []))

        s.hdd = [i for i in s.hdd if i.key not in hide and i.value is not None]
        s.nvme = [i for i in s.nvme if i.key not in hide and i.value is not None]

        order = self.cfg.get("hdd_order")
        if order:
            idx = {k: n for n, k in enumerate(order)}
            s.hdd.sort(key=lambda i: idx.get(i.key, 999))

        for n, item in enumerate(s.hdd, 1):
            item.label = names.get(item.key) or f"HDD{n}"
        for n, item in enumerate(s.nvme, 1):
            item.label = names.get(item.key) or (f"NVMe{n}" if len(s.nvme) > 1 else "NVMe")
