#!/bin/sh
# Holds the shared network namespace and keeps every WireGuard tunnel found in
# /etc/wireguard/*.conf (standard wg-quick format, one per site) up.
#
# Tunnels are supervised rather than started once: on boot the endpoint's DNS
# name may not resolve yet, an endpoint whose address changes needs a
# re-resolve, and files added later (lg wg init) should come up by themselves.
# Every INTERVAL seconds the directory is re-read and each missing tunnel started.
set -u
INTERVAL=${LG_WG_RETRY_INTERVAL:-20}

list_confs() {
  for f in /etc/wireguard/*.conf; do
    [ -e "$f" ] || continue
    # Skip files that are not ready yet (no peer key).
    if grep -q REPLACE_ME "$f"; then continue; fi
    printf '%s\n' "$f"
  done
}
confs=$(list_confs)
[ -n "$confs" ] || echo "netns: no tunnels configured"

is_up() { wg show "$1" >/dev/null 2>&1; }

try_up() {
  name=$(basename "$1" .conf)
  if is_up "$name"; then return 0; fi
  if out=$(wg-quick up "$1" 2>&1); then
    echo "netns: tunnel $name up"
  else
    echo "netns: tunnel $name failed: $(printf '%s' "$out" | tail -n 1)" >&2
    return 1
  fi
}

shutdown() {
  for f in $confs; do
    is_up "$(basename "$f" .conf)" && wg-quick down "$f" >/dev/null 2>&1
  done
  exit 0
}
trap shutdown TERM INT

# Quick initial attempts so a transient DNS failure costs seconds, not INTERVAL.
for f in $confs; do
  n=0
  until try_up "$f" || [ $n -ge 5 ]; do n=$((n+1)); sleep 2; done
done
wg show

while :; do
  sleep "$INTERVAL" & wait $!
  confs=$(list_confs)
  for f in $confs; do try_up "$f" 2>/dev/null || true; done
done
