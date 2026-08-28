"""Diagnostics: show what is detected and suggest how to recover missing sensors."""

from __future__ import annotations

import glob
import os
import shutil

from .sensors import SensorCollector, _hwmon_chips, _hwmon_temps


def _h(nbytes: float) -> str:
    from .sensors import _pretty_size
    return _pretty_size(nbytes)


def _is_private(addr: str) -> bool:
    try:
        import ipaddress
        ip = ipaddress.ip_address(addr)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def run(cfg: dict) -> int:
    print("=" * 62)
    print(" aoo-display · sensor diagnostics")
    print("=" * 62)

    print("\n[ hwmon chips detected ]")
    chips = _hwmon_chips()
    if not chips:
        print("  none — /sys/class/hwmon is not accessible (unprivileged container?)")
    for d, name in chips:
        temps = _hwmon_temps(d)
        t = ", ".join(f"{k}={v}°C" for k, v in temps.items()) or "no temperature"
        print(f"  {os.path.basename(d):<10} {name:<12} {t}")

    print("\n[ block devices ]")
    for p in sorted(glob.glob("/sys/block/sd*") + glob.glob("/sys/block/nvme*")):
        blk = os.path.basename(p)
        model = ""
        for cand in (f"/sys/block/{blk}/device/model", f"/sys/block/{blk}/device/device/model"):
            if os.path.exists(cand):
                model = open(cand).read().strip()
                break
        print(f"  /dev/{blk:<8} {model}")

    print("\n[ tools ]")
    for tool in ("smartctl", "nvme", "sensors", "ip"):
        print(f"  {tool:<10} {'present' if shutil.which(tool) else 'MISSING'}")
    sf = (cfg.get("sensors") or {}).get("sensor_file")
    print(f"  external sensor file: {sf or 'not configured'}"
          + ("" if not sf else (" (present)" if os.path.exists(sf) else " (MISSING)")))

    pcfg = (cfg.get("sensors") or {}).get("proxmox") or {}
    if pcfg.get("enabled"):
        print("\n[ API Proxmox ]")
        from .pve import PveClient
        cl = PveClient(pcfg)
        if not (cl.host and cl.token_id and cl.secret):
            print("  incomplete configuration: host, token_id and token_secret needed")
        else:
            try:
                import socket
                addrs = sorted({a[4][0] for a in socket.getaddrinfo(cl.host, cl.port)})
                private = all(_is_private(a) for a in addrs)
                print(f"  {cl.host}:{cl.port} -> {', '.join(addrs)}"
                      f"{'' if private else '   (public address: traffic leaves the LAN)'}")
                print(f"  TLS certificate check: {'enabled' if cl.cfg.get('verify_tls') else 'disabled'}")
            except OSError as e:
                print(f"  DNS: cannot resolve {cl.host} ({e})")
            try:
                d = cl.fetch()
                print(f"  node {d.get('hostname')}: CPU {d.get('cpu_usage')}%  "
                      f"RAM {d.get('ram_usage')}%  cores {d.get('cpus')}")
                for v in d.get("volumes", []):
                    print(f"     {v['mount']:<18} {v.get('type',''):<9} {v['pct']:5.1f}%   "
                          f"{_h(v['used'])} / {_h(v['total'])}")
                if not d.get("volumes"):
                    print("     no storage returned: check the permissions on /storage")
                if "network" in cl.use_for:
                    n = d.get("net") or {}
                    print(f"  host network: {n.get('ip', 'NOT DETECTED')} on "
                          f"{n.get('iface', '?')}   down {n.get('rx', 0) / 1e6:.1f} MB/s "
                          f"up {n.get('tx', 0) / 1e6:.1f} MB/s")
                    for i in cl.ifaces:
                        if i.get("iface") != "lo":
                            print(f"     {i.get('iface',''):<10} {i.get('type',''):<10}"
                                  f" {i.get('method',''):<8}"
                                  f" {i.get('cidr') or i.get('address') or '(no address)'}"
                                  f"{'  gw ' + i['gateway'] if i.get('gateway') else ''}")
                if cl._dupes:
                    print("  storages on the same filesystem (hidden automatically):")
                    for keep, dropped in cl._dupes.items():
                        print(f"     {keep} = {', '.join(dropped)}")
                    print('     to pick them yourself: "dedupe": false and "storages": [...]')
            except Exception as e:
                print(f"  ERROR: {e}")
                print("  check: address and port 8006, token_id in the form "
                      "user@realm!name, PVEAuditor role on /nodes and /storage")

    print("\n[ full read ]")
    c = SensorCollector(cfg.get("sensors", {}))
    c.read()
    import time
    time.sleep(0.6)
    s = c.read()

    def line(k, v, unit=""):
        print(f"  {k:<16} {'n/a' if v is None else f'{v}{unit}'}")

    line("CPU temp", s.cpu_temp, " °C")
    line("CPU usage", None if s.cpu_usage is None else round(s.cpu_usage, 1), " %")
    line("core temp", len(s.cpu_cores_temp))
    line("core usage", len(s.cpu_cores_usage))
    line("GPU temp", s.gpu_temp, " °C")
    line("GPU usage", s.gpu_usage, " %")
    line("RAM temp", s.ram_temp, " °C")
    line("RAM usage", s.ram_usage, " %")
    print(f"  HDD ({len(s.hdd)}):")
    for i in s.hdd:
        print(f"     {i.key:<10} {i.label:<8} {i.value} °C   {i.detail}")
    print(f"  NVMe ({len(s.nvme)}):")
    for i in s.nvme:
        print(f"     {i.key:<10} {i.label:<8} {i.value} °C   {i.detail}")
    print(f"  volumes: {[v['label'] for v in s.volumes] or 'none configured'}")
    print(f"  network: {s.net.get('iface')} {s.net.get('ip')}")

    # ------------------------------------------------------------- suggestions
    print("\n[ suggestions ]")
    tips = []
    if not s.hdd:
        tips.append(
            "No HDD detected.\n"
            "   • on the HOST: `modprobe drivetemp` (+ `echo drivetemp >> /etc/modules`)\n"
            "   • in LXC: disk temperatures are NOT visible inside the container.\n"
            "     Run aster-sysinfo on the host with\n"
            "       aster-sysinfo --refresh 5 --disk-refresh 30 --smartctl --out /srv/aoo/sensors.txt\n"
            "     mount /srv/aoo in the container (mp0: /srv/aoo,mp=/srv/aoo,ro=1) and set\n"
            '       "sensors": { "sensor_file": "/srv/aoo/sensors.txt" }\n'
            "   • in a VM: pass disks with `qm set <id> -scsiX /dev/disk/by-id/... ` and\n"
            "     enable smartctl with passwordless sudo.")
    if s.cpu_temp is None:
        tips.append("CPU temperature missing: load `coretemp` (Intel) or `k10temp` (AMD) "
                    "on the host and check that /sys/class/hwmon is mounted in the container.")
    if s.gpu_temp is None and s.gpu_usage is None:
        tips.append("GPU not detected: /sys/class/drm/card*/device (passthrough) is needed "
                    "or use the host sensor file.")
    if not s.volumes:
        tips.append('No volumes: add the mounts in "sensors": {"volumes": '
                    '[{"mount": "/", "label": "root"}]}.\n'
                    "   In a container the host pools are not visible: enable "
                    '"sensors": {"proxmox": {"enabled": true, ...}} to read them\n'
                    "     from the Proxmox API without installing anything on the host.")
    if shutil.which("smartctl") and os.geteuid() != 0:
        tips.append("smartctl requires passwordless sudo: add to /etc/sudoers.d/aoo\n"
                    "   aoo ALL=(root) NOPASSWD: /usr/sbin/smartctl")
    print("  all good." if not tips else "")
    for t in tips:
        print(f" ! {t}\n")
    return 0
