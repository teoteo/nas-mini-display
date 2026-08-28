#!/usr/bin/env bash
# Install aoo-display on Debian/Ubuntu. Run as root on the machine the AOOSTAR
# panel is attached to.
set -euo pipefail

DEST=/opt/aoo-display
SRC="$(cd "$(dirname "$0")" && pwd)"
CFG="${1:-config.json}"          # e.g. ./install.sh examples/config.proxmox-lxc.json

echo "==> Dependencies"
if command -v apt-get >/dev/null; then
  apt-get update -qq
  apt-get install -y --no-install-recommends \
    python3 python3-pil python3-serial smartmontools >/dev/null
else
  echo "   apt not available: install python3-pil, python3-serial and smartmontools by hand"
fi

echo "==> Copying files to $DEST"
mkdir -p "$DEST"
rm -rf "$DEST/aoo_display"          # drop the old modules, so no orphan .pyc survives
cp -r "$SRC/aoo_display" "$DEST/"
if [ -f "$DEST/config.json" ]; then
  cp "$DEST/config.json" "$DEST/config.json.bak"
  echo "   existing config KEPT (your changes are safe; copy in config.json.bak)"
  echo "   to start over from $CFG: rm $DEST/config.json and run again"
else
  cp "$SRC/$CFG" "$DEST/config.json"
  echo "   installed $CFG as config.json"
fi
chmod 600 "$DEST/config.json"       # it may hold a Proxmox API token
mkdir -p /var/lib/aoo-display

echo "==> drivetemp module (SATA drive temperatures)"
modprobe drivetemp 2>/dev/null || echo "   drivetemp not available on this kernel"
grep -qx drivetemp /etc/modules 2>/dev/null || echo drivetemp >> /etc/modules

echo "==> systemd service"
if systemctl is-enabled aster-display.service >/dev/null 2>&1; then
  echo "   disabling aster-display.service (it drives the same panel)"
  systemctl disable --now aster-display.service
fi
cp "$SRC/aoo-display.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable aoo-display.service >/dev/null
# restart, not "enable --now": if the service was already running, --now would
# not reload the code we just copied
systemctl restart aoo-display.service
sleep 2
systemctl is-active --quiet aoo-display.service \
  && echo "   service running" \
  || { echo "   FAILED TO START, last log lines:"; journalctl -u aoo-display -n 15 --no-pager; }

echo
echo "Done. Useful commands:"
echo "  systemctl status aoo-display"
echo "  journalctl -u aoo-display -f"
echo "  python3 -m aoo_display.app --config $DEST/config.json --diagnose   # what it sees"
echo "  python3 -m aoo_display.app --config $DEST/config.json --preview /tmp/p --fake"
