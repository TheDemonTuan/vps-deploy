#!/bin/sh
# ops: the boss agent's (and Orca's) hand on every node (mounted at /usr/local/bin/ops).
#   ops nodes                                  the nodes and the addresses ops reaches them at
#   ops <node|all> status|containers|stats|top|ports|firewall
#                  all: every node at once (5 at most), each cut after 60 s (exit 124 or 137 may mean that)
#   ops <node> logs <container> [lines] | inspect <container> | journal [unit] [lines] | unit <unit>
#   ops <node|all> unlock <code>               root for an hour, this chat session only, with the owner's 6-digit code (10 minutes old at most)
#   ops <node|all> lock
#   ops <node> root '<command>'                bash -c as root while unlocked; stdin passes
#   ops <boss node> github <METHOD> /<path> ['<JSON>']  the GitHub API as the owner while unlocked
#   ops <boss node> cloudflare <METHOD> /<path> ['<JSON>']  the Cloudflare API (/client/v4) as the owner while unlocked
#   ops ansible <ansible-playbook arguments>   vps-deploy's site.yml as hermes-ops (unlock first)
# <node>: n1 … n9 or the full name. SSH as hermes-ops, whose ForceCommand (hermes-ops.py on that node)
# allows only these. $OPS_POLICY (/etc/hermes-policy): boss-key, boss-known-hosts, ops-nodes ("<node> <address>").
set -eu
dir=${OPS_POLICY:-/etc/hermes-policy}
# `ops all <read>`: each node's ssh gets SIGTERM after $deadline seconds, SIGKILL $grace seconds later.
deadline=60
grace=5
limit=
# The chat session running this (Hermes sets HERMES_SESSION_ID, Claude Code CLAUDE_CODE_SESSION_ID):
# root works only for the one that unlocked it.
export HERMES_OPS_SESSION="${HERMES_SESSION_ID:-${CLAUDE_CODE_SESSION_ID:+claude-$CLAUDE_CODE_SESSION_ID}}"
run() {
  ip=$1
  shift
  set -- ssh -i "$dir/boss-key" -o UserKnownHostsFile="$dir/boss-known-hosts" -o StrictHostKeyChecking=yes \
    -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR -o SendEnv=HERMES_OPS_SESSION "hermes-ops@$ip" "$*"
  # The limit ends the local ssh only: the node's command may run on.
  [ -z "$limit" ] || set -- timeout -k "$grace" "$limit" "$@"
  "$@"
}
if [ $# -lt 2 ] && [ "${1:-}" != nodes ] || [ "$1" = -h ] || [ "$1" = --help ]; then
  sed -n '2,14p' "$0"
  exit 2
fi
case $1 in
nodes)
  cat "$dir/ops-nodes"
  exit 0
  ;;
ansible)
  shift
  # ops-nodes has the boss's own node at its bridge's gateway; it overrides inventory.py's address
  # (a .yml name: the yaml inventory plugin skips other extensions).
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  inventory=$tmp/ops.yml
  awk 'BEGIN { print "all:"; print "  hosts:" } { printf "    %s:\n      ansible_host: %s\n", $1, $2 }' "$dir/ops-nodes" >"$inventory"
  cd "${OPS_REPO:-/opt/data/workspace/vps-deploy}/ansible"
  PATH=$HOME/.local/ansible/bin:$PATH ansible-playbook -i inventory.py -i "$inventory" \
    -e "{\"ansible_user\": \"hermes-ops\", \"ansible_ssh_private_key_file\": \"$dir/boss-key\",
         \"ansible_ssh_common_args\": \"-o UserKnownHostsFile=$dir/boss-known-hosts -o StrictHostKeyChecking=yes -o SendEnv=HERMES_OPS_SESSION\",
         \"ansible_ssh_transfer_method\": \"piped\", \"ansible_remote_tmp\": \"/root/.ansible/tmp\"}" "$@"
  exit 0
  ;;
all)
  shift
  case ${1:-} in
  # Read-only on the node (hermes-ops.py read()): every node at once. Not quota: its refresh is for the one Home.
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
