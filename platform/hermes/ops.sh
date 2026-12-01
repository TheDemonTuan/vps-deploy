#!/bin/sh
# ops: the boss agent's hand on every node (mounted at /usr/local/bin/ops).
#   ops nodes                                  the nodes and the addresses ops reaches them at
#   ops <node|all> status|containers|stats|top|ports|firewall
#   ops <node> logs <container> [lines] | inspect <container> | journal [unit] [lines] | unit <unit>
#   ops <node|all> unlock <code>               root for an hour, this chat session only, with the owner's 6-digit code (10 minutes old at most)
#   ops <node|all> lock
#   ops <node> root '<command>'                bash -c as root while unlocked; stdin passes
#   ops <boss node> github <METHOD> /<path> ['<JSON>']  the GitHub API as the owner while unlocked
#   ops ansible <ansible-playbook arguments>   vps-deploy's site.yml as hermes-ops (unlock first)
# <node>: n1 … n5 or the full name. SSH as hermes-ops, whose ForceCommand (hermes-ops.py on that node)
# allows only these. /etc/hermes-policy: boss-key, boss-known-hosts, ops-nodes ("<node> <address>").
set -eu
dir=/etc/hermes-policy
# The chat session running this (Hermes sets HERMES_SESSION_ID): root works only for the one that unlocked it.
export HERMES_OPS_SESSION="${HERMES_SESSION_ID:-}"
run() {
  ip=$1
  shift
  ssh -i "$dir/boss-key" -o UserKnownHostsFile="$dir/boss-known-hosts" -o StrictHostKeyChecking=yes \
    -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR -o SendEnv=HERMES_OPS_SESSION "hermes-ops@$ip" "$*"
}
if [ $# -lt 2 ] && [ "${1:-}" != nodes ] || [ "$1" = -h ] || [ "$1" = --help ]; then
  sed -n '2,12p' "$0"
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
  failed=0
  while read -r node ip; do
    echo "== $node"
    run "$ip" "$@" </dev/null || failed=1
  done <"$dir/ops-nodes"
  exit "$failed"
  ;;
esac
ip=$(awk -v n="$1" '$1 == n || index($1, n "-") == 1 { print $2; exit }' "$dir/ops-nodes")
if [ -z "$ip" ]; then
  echo "ops: unknown node $1 (known: $(awk '{printf "%s ", $1}' "$dir/ops-nodes"))" >&2
  exit 2
fi
shift
run "$ip" "$@"
