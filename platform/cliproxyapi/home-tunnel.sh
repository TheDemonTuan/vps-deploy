#!/bin/sh
# home-tunnel.sh PORT TARGET... (cliproxyapi-home-tunnel-<id>.service, platform/cliproxyapi): forward
# 172.31.246.1:PORT to a CLIProxyAPI Home over SSH. A TARGET is HOST,HOSTKEY,HOMEPORT: the node
# (127.0.0.1 for this one), the name of its pinned host key and its Home's port there; the first is
# the Home this port belongs to. A Home that does not answer (no SSH, or /management.html failing
# three checks in a row: 15 s) hands the address to the next, so a CLIProxyAPI still finds a Home
# there, at its start too (8327 is in every enrollment). A fallback looks at the first every 30 s
# through a second forward, on 127.0.0.1:PORT+10000, and gives the address back once it answers.
set -u
port=$1
shift
first=$1
forward() { # LISTEN TARGET
  host=${2%%,*}
  rest=${2#*,}
  exec ssh -N -T -F /dev/null -i /etc/platform/cpa_home_key -o IdentitiesOnly=yes -o BatchMode=yes \
    -o ExitOnForwardFailure=yes -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o ConnectTimeout=5 \
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/etc/platform/known_hosts -o GlobalKnownHostsFile=/dev/null \
    -o HostKeyAlias="${rest%%,*}" -L "$1:172.31.246.1:${rest#*,}" "cpa-home@$host"
}
answers() { curl -fs -m 3 -o /dev/null "http://$1/management.html"; }
first_back() {
  forward "127.0.0.1:$((port + 10000))" "$first" &
  probe=$!
  ok=1
  for _ in 1 2 3 4 5; do
    sleep 1
    if answers "127.0.0.1:$((port + 10000))"; then ok=0; break; fi
  done
  kill "$probe" 2>/dev/null
  wait "$probe" 2>/dev/null
  return "$ok"
}
for t in "$@"; do
  forward "172.31.246.1:$port" "$t" &
  pid=$!
  bad=0
  since=0
  while sleep 5 && kill -0 "$pid" 2>/dev/null; do
    if answers "172.31.246.1:$port"; then bad=0; else bad=$((bad + 1)); fi
    [ "$bad" -lt 3 ] || break
    [ "$t" != "$first" ] || continue
    since=$((since + 1))
    [ "$since" -ge 6 ] || continue
    since=0
    # Back to the first: systemd starts this again (Restart=always).
    if first_back; then
      kill "$pid"
      exit 0
    fi
  done
  kill "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
done
exit 1
