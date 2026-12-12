#!/bin/sh
# ops: the Orca server's hand on every node (platform/orca/ops.sh, mounted at /usr/local/bin/ops).
#   ops nodes                                  the nodes and the addresses ops reaches them at
#   ops <node|all> status|containers|stats|top|ports|firewall
#                  all: every node at once (5 at most), each cut after 60 s (exit 124 or 137 may mean that)
#   ops <node> logs <container> [lines] | inspect <container> | journal [unit] [lines] | unit <unit>
#   ops <node|all> root '<command>'            bash -c as root; stdin passes
#   ops ansible <ansible-playbook arguments>   vps-deploy's site.yml as orca-ops, root through sudo
# <node>: n1 … n9 or the full name. SSH as orca-ops (ansible/roles/ops), which may sudo anything: no
# code, the owner's choice (2026-12-13). $OPS_POLICY (/etc/orca-policy): ops-key, ops-known-hosts,
# ops-nodes ("<node> <address>").
set -eu
dir=${OPS_POLICY:-/etc/orca-policy}
# `ops all <read>`: each node's ssh gets SIGTERM after $deadline seconds, SIGKILL $grace seconds later.
deadline=60
grace=5
limit=
# The verb as a root command line on the node.
remote() {
  verb=$1
  shift
  case $verb in
  status) echo 'uptime; free -h; df -h -x tmpfs -x devtmpfs -x overlay; systemctl --failed --no-pager; docker ps -a --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"' ;;
  containers) echo 'docker ps -a --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"' ;;
  stats) echo 'docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}\t{{.BlockIO}}\t{{.PIDs}}"' ;;
  top) echo 'ps -eo pid,user,%cpu,%mem,rss,etime,comm --sort=-%cpu | head -n 41' ;;
  ports) echo 'ss -tulpn' ;;
  firewall) echo 'nft -t list ruleset' ;;
  logs) echo "docker logs --timestamps --tail $(q "${2:-200}") $(q "$1")" ;;
  # Without the environment: it holds the container's secrets.
  inspect) echo "docker inspect $(q "$1") | python3 -c 'import json, sys; d = json.load(sys.stdin); [c.get(\"Config\", {}).pop(\"Env\", None) for c in d]; print(json.dumps(d, indent=1))'" ;;
  journal)
    case ${1:-} in '' | *[!0-9]*) echo "journalctl --no-pager -n $(q "${2:-200}") ${1:+-u $(q "$1")}" ;; *) echo "journalctl --no-pager -n $(q "$1")" ;; esac ;;
  unit) echo "systemctl status --no-pager -l -n 50 $(q "$1")" ;;
  root) echo "$*" ;;
  *) echo "ops: unknown request $verb" >&2; return 2 ;;
  esac
}
# One word for the node's shell, whatever it holds.
q() { printf "'%s'" "$(printf %s "$1" | sed "s/'/'\\\\''/g")"; }
run() {
  ip=$1
  shift
  cmd=$(remote "$@") || exit 2
  set -- ssh -i "$dir/ops-key" -o UserKnownHostsFile="$dir/ops-known-hosts" -o StrictHostKeyChecking=yes \
    -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "orca-ops@$ip" "sudo -n bash -c $(q "$cmd")"
  # The limit ends the local ssh only: the node's command may run on.
  [ -z "$limit" ] || set -- timeout -k "$grace" "$limit" "$@"
  "$@"
}
if [ $# -lt 2 ] && [ "${1:-}" != nodes ] || [ "$1" = -h ] || [ "$1" = --help ]; then
  sed -n '2,11p' "$0"
  exit 2
fi
case $1 in
nodes)
  cat "$dir/ops-nodes"
  exit 0
  ;;
ansible)
  shift
  # ops-nodes has the server's own node at its bridge's gateway; it overrides inventory.py's address
  # (a .yml name: the yaml inventory plugin skips other extensions).
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  inventory=$tmp/ops.yml
  awk 'BEGIN { print "all:"; print "  hosts:" } { printf "    %s:\n      ansible_host: %s\n", $1, $2 }' "$dir/ops-nodes" >"$inventory"
  cd "${OPS_REPO:-$HOME/work/coding/vps-deploy}/ansible"
  PATH=$HOME/.local/ansible/bin:$PATH ansible-playbook -i inventory.py -i "$inventory" \
    -e "{\"ansible_user\": \"orca-ops\", \"ansible_ssh_private_key_file\": \"$dir/ops-key\",
         \"ansible_ssh_common_args\": \"-o UserKnownHostsFile=$dir/ops-known-hosts -o StrictHostKeyChecking=yes\"}" "$@"
  exit 0
  ;;
all)
  shift
  case ${1:-} in
  # Read-only: every node at once.
  status | containers | stats | top | ports | firewall | logs | inspect | journal | unit) ;;
  *)
    failed=0
    while read -r node ip; do
      echo "== $node"
      run "$ip" "$@" </dev/null || failed=1
    done <"$dir/ops-nodes"
    exit "$failed"
    ;;
  esac
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  # Stopped, ops still removes the nodes' output; calls already running end at their own limit.
  trap 'exit 130' INT
  trap 'exit 143' TERM
  # One snapshot of the nodes for the calls and the report.
  awk NF "$dir/ops-nodes" >"$tmp/nodes"
  if [ ! -s "$tmp/nodes" ]; then
    echo "ops: no nodes in $dir/ops-nodes" >&2
    exit 2
  fi
  limit=$deadline
  i=0
  while read -r node ip; do
    i=$((i + 1))
    { run "$ip" "$@" </dev/null >"$tmp/$i.out" 2>"$tmp/$i.err" && echo 0 >"$tmp/$i.rc" || echo $? >"$tmp/$i.rc"; } &
    [ $((i % 5)) -ne 0 ] || wait # at most 5 calls at a time
  done <"$tmp/nodes"
  wait
  # Each node's block in the snapshot's order: its stdout, then its stderr on stderr.
  failed=
  i=0
  while read -r node ip; do
    i=$((i + 1))
    if ! rc=$(cat "$tmp/$i.rc" 2>/dev/null); then st='no result'; elif [ "$rc" = 0 ]; then st=; else st="exit $rc"; fi
    echo "== $node${st:+ ($st)}"
    cat "$tmp/$i.out" && cat "$tmp/$i.err" >&2 || st=${st:-output lost}
    [ -z "$st" ] || failed="$failed $node ($st)"
  done <"$tmp/nodes"
  if [ -n "$failed" ]; then
    echo "ops: failed on$failed" >&2
    exit 1
  fi
  exit 0
  ;;
esac
ip=$(awk -v n="$1" '$1 == n || index($1, n "-") == 1 { print $2; exit }' "$dir/ops-nodes")
if [ -z "$ip" ]; then
  echo "ops: unknown node $1 (known: $(awk '{printf "%s ", $1}' "$dir/ops-nodes"))" >&2
  exit 2
fi
shift
run "$ip" "$@"
