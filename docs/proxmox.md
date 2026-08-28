# Running inside a Proxmox container

If the USB panel was passed through to an LXC container, that container is where this
service runs — and it will be missing two things.

## What a container sees, and what it does not

`/sys` is shared with the host, so **hardware temperatures are real**: SATA drives via
`drivetemp`, CPU via `coretemp`/`k10temp`, the GPU via `amdgpu`, memory modules via
`spd5118`. Nothing special is needed for those.

`/proc` is a different story: lxcfs masks it so that a container sees only its own CPUs
and memory limit. A container with 2 cores and 512 MB will faithfully report the usage
of 2 cores and 512 MB, which is not what you want on a NAS display. And the host's
storage pools are not mounted in the container at all, so the storage page has nothing
to show.

Three ways to close the gap, from least to most invasive.

## 1. Proxmox API token (recommended)

Nothing is installed on the host, nothing is mounted, the container is not restarted.
One read-only token gives you the host's CPU, memory, uptime, load, network and the fill
level of every configured storage — including ZFS pools, where Proxmox already accounts
for the child datasets.

On the host, once:

```shell
pveum user add display@pve --comment "LCD display (read-only)"
pveum acl modify /nodes/$(hostname) --users display@pve --roles PVEAuditor
pveum acl modify /storage           --users display@pve --roles PVEAuditor
pveum user token add display@pve lcd --privsep 0
```

The last command prints the secret once. In the container's `config.json`:

```json
"sensors": {
  "proxmox": {
    "enabled": true,
    "host": "192.168.1.10",
    "node": "proxmox",
    "token_id": "display@pve!lcd",
    "token_secret": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
    "use_for": ["volumes", "cpu_usage", "ram_usage", "ram_bytes",
                "uptime", "load", "network", "hostname"]
  }
}
```

Then `chmod 600` the file, run `--diagnose` and restart the service.

Notes that save time:

- `node` is the host's **hostname**, not its address. Get it wrong and the client will
  tell you the valid names in the log and carry on with the right one.
- `host` may be a DNS name. `--diagnose` prints the address it resolves to and warns
  when that address is public, which would mean your API traffic is leaving the LAN.
- `verify_tls` is `false` by default because Proxmox ships a self-signed certificate.
  With a real certificate, and connecting by the name it was issued for, set it to
  `true`.
- Several storages often report the same used/total because they sit on one filesystem
  — for example directories inside a ZFS pool. They are collapsed into one bar, keeping
  the pool rather than one of its directories. Turn this off with `"dedupe": false` and
  pick what you want with `"storages": [...]`.
- Mounts that are not Proxmox storages — a manually mounted USB disk, an NFS share
  outside the storage configuration — are invisible to the API. Add them under
  *Datacenter → Storage* as a Directory if you want them on the display.

`use_for` is the control: remove `network` and the page goes back to the container's
address and traffic, remove `cpu_usage` and the chart goes back to the container's load,
and so on.

### Security

The token sits in a plain-text file, so keep the config at `chmod 600`. `PVEAuditor` is
a read-only role and the ACLs above restrict it to one node and the storage tree, so the
worst case is disclosure of metrics you are already showing on a screen. Rotate it with:

```shell
pveum user token remove display@pve lcd
pveum user token add    display@pve lcd --privsep 0
```

## Alternatives without the API

### 2. aster-sysinfo on the host

Upstream's collector, from
[aoostar-rs](https://github.com/dev-zetta/aoostar-rs), writes all sensors to a file. Run
it on the host and share the directory read-only with the container:

```shell
# on the host
aster-sysinfo --refresh 5 --disk-refresh 30 --smartctl --out /srv/aoo/sensors.txt
pct set <CTID> -mp0 /srv/aoo,mp=/srv/aoo,ro=1     # needs a container restart
```

`aster-sysinfo.service` in the repository root is ready to copy to
`/etc/systemd/system/`. In the container:

```json
"sensors": {
  "sensor_file": "/srv/aoo/sensors.txt",
  "prefer_file": ["cpu_usage", "ram_usage", "ram_bytes", "cores"]
}
```

Listing fields rather than `true` matters here: take CPU and memory from the host, but
keep temperatures and drives from local readings, which are more precise.
`aster-sysinfo` indexes drives by model, so four identical drives collapse into a single
entry — the local readings are per-device.

This route gives you sensors but not volumes; combine it with the next one.

### 3. A small script on the host for volumes

`host/aoo-volumes.sh` writes the fill level of any list of mount points and ZFS datasets
to a JSON file, driven by `aoo-volumes.service` and its timer, once a minute:

```shell
install -m 755 host/aoo-volumes.sh /usr/local/bin/aoo-volumes.sh
cp host/aoo-volumes.service host/aoo-volumes.timer /etc/systemd/system/
# edit the paths in the .service, then
systemctl daemon-reload && systemctl enable --now aoo-volumes.timer
```

```json
"sensors": { "volumes_file": "/srv/aoo/volumes.json" }
```

It accepts both mount points (`"Backup=/mnt/pve/ProxmoxBackup"`) and ZFS datasets
(`"Tank=tank"`), using `zfs list` for the latter: `df` on the root of a pool reports
almost nothing used, because the data lives in the child datasets.

## Running on a VM instead

A virtual machine sees neither `/sys` nor the physical drives, so temperatures are gone
too, not just usage. Either pass the disks through
(`qm set <id> -scsiX /dev/disk/by-id/...` plus `smartctl` with password-less sudo), or
use the API token, which is indifferent to how the guest is virtualised.
