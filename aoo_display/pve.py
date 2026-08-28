"""
Data source via the Proxmox VE API.

A low-impact alternative to aster-sysinfo + aoo-volumes.sh on the host: it installs
nothing, and needs no bind mount nor container restarts. All it takes is a read-only
token (PVEAuditor role), and it gives two things not visible from the container:

  * /nodes/<node>/status   -> HOST CPU and RAM, uptime, load, number of cores
  * /nodes/<node>/storage  -> used space of every configured storage (ZFS included)

The calls run in a separate thread with a cache: the rendering loop never stops
to wait for the network.

Stdlib only (urllib), no extra dependencies.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

DEFAULT_FIELDS = ("volumes", "cpu_usage", "ram_usage", "ram_bytes", "uptime", "load")

# Preference order when several storages share the same space: the real container
# (ZFS pool, LVM thinpool, btrfs volume) wins over the directories it hosts.
_TYPE_ORDER = ("zfspool", "zfs", "lvmthin", "lvm", "btrfs", "rbd", "cephfs",
               "pbs", "nfs", "cifs", "dir")


def _type_rank(t: str) -> int:
    return _TYPE_ORDER.index(t) if t in _TYPE_ORDER else len(_TYPE_ORDER)


class PveClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self.host = self.cfg.get("host")
        self.port = int(self.cfg.get("port", 8006))
        self.node = self.cfg.get("node")
        self.token_id = self.cfg.get("token_id", "")
        self.secret = self.cfg.get("token_secret", "")
        self.timeout = float(self.cfg.get("timeout", 5))
        self.interval = float(self.cfg.get("refresh_seconds", 30))
        self.only = set(self.cfg.get("storages") or [])
        self.labels = dict(self.cfg.get("labels") or {})
        self.use_for = set(self.cfg.get("use_for") or DEFAULT_FIELDS)

        self._ctx = ssl.create_default_context()
        if not self.cfg.get("verify_tls", False):
            # PVE uses a self-signed certificate by default
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE

        self._node_ok = False
        self._dupes: dict[str, list[str]] = {}
        self._logged_dupes = False
        self._logged_net_err = False
        self.ifaces: list = []
        self.data: dict = {}          # last valid result
        self.error: str | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ http
    def _get(self, path: str):
        url = f"https://{self.host}:{self.port}/api2/json{path}"
        req = urllib.request.Request(url)
        req.add_header("Authorization", f"PVEAPIToken={self.token_id}={self.secret}")
        with urllib.request.urlopen(req, timeout=self.timeout, context=self._ctx) as r:
            return json.loads(r.read().decode()).get("data")

    def _resolve_node(self) -> str | None:
        """Check the configured node against /nodes; if it does not exist, pick one.

        The node name is the hostname of the Proxmox host, not its address: it is
        the most common configuration mistake, so we fix it ourselves.
        """
        if self._node_ok:
            return self.node
        names = [n.get("node") for n in (self._get("/nodes") or [])]
        if self.node and self.node in names:
            self._node_ok = True
            return self.node
        if self.node:
            log.warning("node '%s' does not exist, available nodes: %s",
                        self.node, ", ".join(names) or "none")
        nodes = self._get("/nodes") or []
        online = [n for n in nodes if n.get("status") == "online"] or nodes
        if online:
            self.node = online[0]["node"]
            self._node_ok = True
            log.info("using Proxmox node '%s'", self.node)
        return self.node

    # ------------------------------------------------------------ collection
    def fetch(self) -> dict:
        node = self._resolve_node()
        if not node:
            raise RuntimeError("no Proxmox node found")

        out: dict = {}
        st = self._get(f"/nodes/{node}/status") or {}
        if st.get("cpu") is not None:
            out["cpu_usage"] = round(float(st["cpu"]) * 100, 1)
        mem = st.get("memory") or {}
        if mem.get("total"):
            out["ram_total"] = float(mem["total"])
            out["ram_used"] = float(mem.get("used", 0))
            out["ram_usage"] = round(out["ram_used"] / out["ram_total"] * 100, 1)
        if st.get("uptime"):
            out["uptime_sec"] = float(st["uptime"])
        load = st.get("loadavg")
        if load:
            try:
                out["load"] = tuple(float(x) for x in load[:3])
            except (TypeError, ValueError):
                pass
        cpus = (st.get("cpuinfo") or {}).get("cpus")
        if cpus:
            out["cpus"] = int(cpus)
        out["hostname"] = node

        if "network" in self.use_for:
            try:
                out["net"] = self._network(node)
            except Exception as e:
                if not self._logged_net_err:
                    self._logged_net_err = True
                    log.warning("host network not readable (%s): the Network page "
                                "stays on the local one", e)

        vols = []
        for s in sorted(self._get(f"/nodes/{node}/storage") or [],
                        key=lambda x: str(x.get("storage"))):
            name = s.get("storage")
            if self.only and name not in self.only:
                continue
            total = float(s.get("total") or 0)
            if not total or not s.get("enabled", 1) or not s.get("active", 1):
                continue
            used = float(s.get("used") or 0)
            vols.append({"label": self.labels.get(name, name), "mount": name,
                         "type": s.get("type", ""),
                         "used": used, "total": total,
                         "pct": max(0.0, min(100.0, used / total * 100))})

        # Several storages can sit on the same filesystem (typical of the "dir" types
        # and of NFS shares): PVE reports the space of the underlying volume for each
        # of them, so they would show up as identical, repeated bars.
        if self.cfg.get("dedupe", True) and not self.only:
            # Among the duplicates it keeps the real container (the ZFS pool, the LVM
            # thinpool) instead of one of the directories inside it.
            groups: dict[tuple, list[dict]] = {}
            for v in vols:
                groups.setdefault((round(v["total"]), round(v["used"])), []).append(v)
            unique = []
            for members in groups.values():
                members.sort(key=lambda v: (_type_rank(v.get("type", "")), v["mount"]))
                keep, rest = members[0], members[1:]
                unique.append(keep)
                if rest:
                    self._dupes.setdefault(keep["mount"], []).extend(
                        sorted(v["mount"] for v in rest))
            unique.sort(key=lambda v: v["mount"])
            if len(unique) != len(vols) and not self._logged_dupes:
                self._logged_dupes = True
                for keep, dropped in self._dupes.items():
                    log.info("storages on the same filesystem as '%s', not shown: %s",
                             keep, ", ".join(dropped))
            vols = unique

        out["volumes"] = vols
        return out

    # --------------------------------------------------------------- network
    def _network(self, node: str) -> dict:
        """HOST address and traffic.

        The traffic comes from the node RRD data (netin/netout in bytes/s): the
        same ones the Proxmox web UI draws in the "Network traffic" graph.
        The address comes from the interface configuration, preferring the one
        with the default gateway.
        """
        net: dict = {}

        ifaces = self._get(f"/nodes/{node}/network") or []
        self.ifaces = ifaces                  # for --diagnose

        def addr_of(i) -> str:
            return i.get("address") or str(i.get("cidr", "")).split("/")[0]

        cand = [i for i in ifaces if i.get("iface") != "lo" and i.get("active", 1)]
        with_addr = [i for i in cand if addr_of(i)]
        pick = (next((i for i in with_addr if i.get("gateway")), None)
                or next((i for i in with_addr if i.get("type") == "bridge"), None)
                or (with_addr[0] if with_addr else None)
                # interface on DHCP: the address is missing, but the name is not
                or next((i for i in cand if i.get("gateway")), None)
                or next((i for i in cand if i.get("type") == "bridge"), None))
        if pick:
            net["iface"] = pick.get("iface", "")
            if addr_of(pick):
                net["ip"] = addr_of(pick)

        if not net.get("ip"):
            # Fallback: the address we are talking to the host with. It is by
            # definition a valid address at which the host is reachable, and it
            # covers the case of interfaces configured with DHCP.
            try:
                import socket
                infos = socket.getaddrinfo(self.host, self.port,
                                           proto=socket.IPPROTO_TCP)
                v4 = [i[4][0] for i in infos if i[0] == socket.AF_INET]
                net["ip"] = (v4 or [infos[0][4][0]])[0]
            except (OSError, IndexError):
                pass

        rrd = self._get(f"/nodes/{node}/rrddata?timeframe=hour&cf=AVERAGE") or []
        for row in reversed(rrd):             # the last samples can be empty
            if row.get("netin") is not None and row.get("netout") is not None:
                net["rx"] = float(row["netin"])
                net["tx"] = float(row["netout"])
                break
        return net

    # ---------------------------------------------------------------- thread
    def start(self) -> None:
        if not (self.host and self.token_id and self.secret):
            log.warning("Proxmox: incomplete configuration (host/token), disabled")
            return

        def loop():
            backoff = self.interval
            while not self._stop.is_set():
                try:
                    d = self.fetch()
                    with self._lock:
                        self.data = d
                        self.error = None
                    backoff = self.interval
                except urllib.error.HTTPError as e:
                    why = ("invalid token or missing permissions"
                           if e.code in (401, 403) else e.reason)
                    self._fail(f"HTTP {e.code} ({why})")
                    backoff = min(300.0, backoff * 2)
                except Exception as e:
                    self._fail(str(e))
                    backoff = min(300.0, backoff * 2)
                self._stop.wait(backoff)

        self._thread = threading.Thread(target=loop, name="pve", daemon=True)
        self._thread.start()

    def _fail(self, msg: str) -> None:
        with self._lock:
            first = self.error is None
            self.error = msg
        if first:
            log.warning("Proxmox not reachable: %s", msg)

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.data)
