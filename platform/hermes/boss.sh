#!/bin/sh
# boss: the boss agent's hand on the other nodes' Hermes agents (mounted at /usr/local/bin/boss).
#   boss list                       every agent: state, start, restarts, OOM kill
#   boss <agent> status | restart
#   boss <agent> logs [lines]
#   boss <agent> exec '<command>'   sh -c in its container as hermes, in /opt/data; stdin passes
# SSH as hermes-boss, whose ForceCommand (hermes-boss.py on that node) allows only these.
# /etc/hermes-policy: boss-key, boss-known-hosts, boss-agents ("<agent> <node address>" lines).
set -eu
dir=/etc/hermes-policy
run() {
  ip=$1
  shift
  ssh -i "$dir/boss-key" -o UserKnownHostsFile="$dir/boss-known-hosts" -o StrictHostKeyChecking=yes \
    -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "hermes-boss@$ip" "$*"
}
if [ $# -eq 0 ] || [ "$1" = -h ] || [ "$1" = --help ]; then
  sed -n '2,7p' "$0"
  exit 2
fi
if [ "$1" = list ]; then
  for ip in $(awk '{print $2}' "$dir/boss-agents" | sort -u); do run "$ip" list; done
  exit 0
fi
ip=$(awk -v a="$1" '$1 == a {print $2}' "$dir/boss-agents")
if [ -z "$ip" ]; then
  echo "boss: unknown agent $1 (known: $(awk '{printf "%s ", $1}' "$dir/boss-agents"))" >&2
  exit 2
fi
run "$ip" "$@"
