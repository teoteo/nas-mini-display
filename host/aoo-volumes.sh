#!/usr/bin/env bash
# Collect volume usage on the Proxmox HOST and write it as JSON, because these
# mounts are not visible from inside an LXC container.
#
# Usage:  aoo-volumes.sh <output-file> "Label=/path" ["Label=pool/dataset"] ...
#
# ZFS datasets are read with `zfs list` (used + available): `df` on the root of a
# pool would report almost nothing used, because the data lives in the children.
set -uo pipefail

OUT="${1:?usage: $0 <output-file> \"Label=/path\" ...}"
shift

json_escape() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'; }

emit=()
for spec in "$@"; do
  label="${spec%%=*}"
  path="${spec#*=}"
  used=""; total=""

  # ZFS dataset: "pool" or "pool/dataset" (no leading slash)
  if [[ "$path" != /* ]] && command -v zfs >/dev/null; then
    read -r u a < <(zfs list -Hp -o used,available "$path" 2>/dev/null)
    if [[ -n "${u:-}" && -n "${a:-}" ]]; then
      used="$u"; total="$((u + a))"
    fi
  fi

  # ordinary mount point
  if [[ -z "$used" ]]; then
    read -r size usedb < <(df -B1 --output=size,used "$path" 2>/dev/null | tail -1)
    if [[ -n "${size:-}" && "$size" =~ ^[0-9]+$ ]]; then
      used="$usedb"; total="$size"
    fi
  fi

  [[ -z "$used" ]] && continue
  emit+=("{\"label\":\"$(json_escape "$label")\",\"mount\":\"$(json_escape "$path")\",\"used\":$used,\"total\":$total}")
done

tmp="$(mktemp "${OUT}.XXXXXX")"
{
  printf '['
  for i in "${!emit[@]}"; do
    [[ $i -gt 0 ]] && printf ','
    printf '%s' "${emit[$i]}"
  done
  printf ']\n'
} > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$OUT"
