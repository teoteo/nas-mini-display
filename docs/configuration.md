# Configuration reference

Everything lives in one JSON file, passed with `--config`. The service reads
`/opt/aoo-display/config.json`. Any key you leave out falls back to its default, so a
minimal file is perfectly valid — `config.json` in the repository root is a fully
commented starting point (keys beginning with `_` are comments and are ignored).

After editing: `systemctl restart aoo-display`.

## Display and timing

| Key | Default | Meaning |
|---|---|---|
| `device` | `"auto"` | Serial device. `auto` finds it by USB VID:PID. |
| `usb` | `"0416:90a1"` | VID:PID used by `auto`. |
| `refresh_seconds` | `1.0` | How often the current page is redrawn. |
| `chunk_batch` | `1` | Commands per serial write. **Leave at 1** unless `--test-pattern` proves a higher value works; the firmware expects one command per USB packet. |
| `flush_each_write` | `true` | Flush after every write. Same reason. |
| `full_refresh_seconds` | `300` | Force a complete frame periodically, to recover if the panel's framebuffer drifts out of sync. `0` disables. |
| `display_on_hour` / `display_off_hour` | `null` | Hours (0–23) between which the panel is on. Both `null` means always on. |
| `off_on_exit` | `true` | Switch the panel off when the service stops. |
| `write_only` | `true` | Do not wait for the panel's acknowledgements. |

## Formatting

| Key | Default | Meaning |
|---|---|---|
| `font` | `null` | Path to a TTF. Falls back to DejaVu Sans. |
| `decimals` | `1` | Decimal places on values. Automatically dropped when a page has many bars. |
| `decimal_comma` | `true` | `52,7` instead of `52.7`. |
| `show_disk_models` | `false` | Print the drive model under its label. |
| `show_current_value` | `true` | Current value in the corner of area charts. |

## Charts

```json
"graph": {
  "window_hours": 5,
  "sample_seconds": 30,
  "buckets": 150,
  "tick_minutes": 60,
  "history_file": "/var/lib/aoo-display/history.json"
}
```

`window_hours` is the width of the area charts and `sample_seconds` how often a sample
is taken, so the two together decide the file size — five hours at 30 s is 600 points
per metric, a few tens of kB. `buckets` is the horizontal resolution when drawing,
`tick_minutes` the spacing of the time labels. Set `history_file` to `null` to keep
history in memory only, losing it on restart.

## Sensors

```json
"sensors": {
  "smartctl": false,
  "disk_refresh_seconds": 20,
  "interface": null,
  "volumes": [{ "mount": "/", "label": "root" }],
  "labels": { "sda": "HDD1", "nvme0": "System" },
  "hide": ["sde", "sdf"],
  "hdd_order": ["sdc", "sda", "sdb", "sdd"]
}
```

| Key | Meaning |
|---|---|
| `smartctl` | Query drives that `drivetemp` cannot read. Needs `smartctl` and password-less sudo when not running as root. Off by default because polling can wake sleeping or USB drives. |
| `disk_refresh_seconds` | How often drive temperatures are re-read; other sensors follow `refresh_seconds`. |
| `interface` | Network interface to show. `null` picks the busiest one. |
| `volumes` | Mount points for the storage page. |
| `labels` | Rename devices. The key is the device name (`sda`, `nvme0`). |
| `hide` | Devices to exclude everywhere — also from `smartctl` polling. |
| `hdd_order` | Explicit ordering; anything unlisted goes last. |

## Proxmox API

Only relevant when running inside a container or VM. See
[proxmox.md](proxmox.md) for how to create the token.

```json
"proxmox": {
  "enabled": true,
  "host": "192.168.1.10",
  "port": 8006,
  "node": "proxmox",
  "token_id": "display@pve!lcd",
  "token_secret": "…",
  "verify_tls": false,
  "refresh_seconds": 30,
  "timeout": 5,
  "dedupe": true,
  "storages": [],
  "labels": { "local": "pve-root" },
  "use_for": ["volumes", "cpu_usage", "ram_usage", "ram_bytes",
              "uptime", "load", "network", "hostname"]
}
```

| Key | Meaning |
|---|---|
| `node` | The host's *hostname*, not its address. If it is wrong, the client asks the API for the real node names, logs them and uses the right one. |
| `verify_tls` | `false` for Proxmox's self-signed certificate. Set `true` if you have a real certificate and connect by that name. |
| `storages` | Allow-list of storage names. Empty means all of them. |
| `dedupe` | Collapse storages that report identical used/total — they share one filesystem. The container type (`zfspool`, `lvmthin`) is kept over the directories inside it. |
| `use_for` | Which values come from the API: `volumes`, `cpu_usage`, `ram_usage`, `ram_bytes`, `uptime`, `load`, `hostname`, `network`. |

`network` replaces the network page with the host's address and traffic. Traffic comes
from the node's RRD data — the same source as the "Network traffic" graph in the web UI
— so it is a 60-second average and cumulative totals are not available.

Calls run on a separate thread with a cache and a timeout, backing off if the host does
not answer, so the display never blocks on the network.

## External sensor files

An alternative to the API, useful if you prefer not to expose one. See
[proxmox.md](proxmox.md#alternatives-without-the-api).

| Key | Meaning |
|---|---|
| `sensor_file` | File written by `aster-sysinfo --out`. |
| `sensor_file_max_age` | Seconds after which the file is considered stale and ignored. |
| `prefer_file` | `true`, `false`, or a list of fields the file should override: `cpu_temp`, `gpu_temp`, `ram_temp`, `cpu_usage`, `ram_usage`, `gpu_usage`, `ram_bytes`, `cores`, `hostname`, `disks`. Without it the file only fills gaps. |
| `volumes_file` | JSON list of `{label, used, total}` written by `host/aoo-volumes.sh`. |
| `volumes_file_max_age` | Same idea for the volumes file. |

## Scales

A scale is a list of `[value, colour]` stops. Two stops sharing a value produce an
abrupt change — that is how a threshold is expressed; inside a band the colour fades.

```json
"scales": {
  "storage": [[0, "#7FD8FF"], [60, "#12A8F0"],
              [60, "#FFDD4D"], [80, "#FF9A0A"],
              [80, "#FF4438"], [100, "#F01008"]],
  "cpu":     [[0, "#7EC8FF"], [75, "#1665F5"],
              [75, "#FFDD4D"], [88, "#FF9A0A"],
              [88, "#FF4438"], [100, "#F01008"]],
  "load":    [[0, "#7BE05A"], [40, "#C8DE33"], [62, "#EAD622"],
              [82, "#FFA22B"], [100, "#FF3B30"]],
  "percent": [[0, "#34D399"], [60, "#FFDD4D"], [85, "#FF9A0A"], [95, "#FF4438"]]
}
```

`storage` applies to drives and memory temperature, `cpu` to CPU and GPU temperature,
`load` is the vertical gradient of the area charts, `percent` is used for utilisation
bars and the storage page.

## Pages

The `pages` array is the rotation, in order. `seconds` is how long each one stays up.
Set `"enabled": false` to keep a page in the file without showing it.

| `type` | Options | Shows |
|---|---|---|
| `overview_temp` | `aggregate`: `max` (default) or `avg` | One bar per group: HDD, NVMe, CPU, GPU, RAM |
| `detail` | `group`: `hdd`, `nvme`, `cpu`; `min_items` | One bar per device or per core |
| `detail_pair` | `group`: `cpu`, `gpu`, `ram` | Temperature and utilisation together |
| `area` | `metric`: `cpu`, `gpu`, `ram`; `title` | Usage over `graph.window_hours` |
| `network` | `link_mbit` (bar scale only) | Address, throughput, uptime, load |
| `storage` | `max_rows` (default 8), `sort`: `pct` or `config` | Fill level of each volume |

`min_items` hides a page until it has at least that many entries — useful for the
per-core CPU page, which is not worth showing for two cores.

Example of a shorter rotation:

```json
"pages": [
  { "type": "overview_temp", "seconds": 6 },
  { "type": "detail", "group": "hdd", "seconds": 3 },
  { "type": "area", "metric": "cpu", "seconds": 6 },
  { "type": "storage", "seconds": 5 }
]
```
