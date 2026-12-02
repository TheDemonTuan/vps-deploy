#!/usr/bin/env bash
# lapi.sh: keep the fleet's one CrowdSec LAPI on the PostgreSQL leader (platform/postgres), which
# holds its database, so it moves with the leader and a lost node does not take it along.
#   lapi.sh reconcile         platform-lapi.timer, every 5 s on every node
#   lapi.sh agent             crowdsec-lapi.service's condition: this node runs the agent only
#   lapi.sh agent-or-leader   crowdsec.service's condition: an agent always starts, the LAPI only
#                             on the leader (a node back from a reboot or cut off serves none)
#   lapi.sh here              the controller's condition: this node serves the LAPI and leads
# The leader runs crowdsec with the API server (lapi.yaml.local, from ansible/roles/crowdsec).
# Every other node runs the agent only (agent.yaml.local) behind crowdsec-lapi.service, an SSH
# forward of its 172.31.254.1:8080 to a database node's (the other one, or either from a node
# without PostgreSQL); a database node that is not the leader forwards in turn. The Telegram/
# Cloudflare controller runs only on the LAPI node (peer.sh starts it there, this stops it).
# State: /var/lib/platform-peer/lapi, "here" or "agent", written once settled.
set -euo pipefail
umask 077
# A new node has no peer.env until the peer role (after crowdsec in site.yml): it is no leader yet,
# and its tunnel (ExecCondition "agent") must start without it.
[ -n "${NODE:-}" ] || [ ! -e /etc/platform/peer.env ] || . /etc/platform/peer.env
conf=/etc/crowdsec/config.yaml.local
# Patroni on this node's mesh address (127.0.45.<n> for n<n>, group_vars postgres_mesh) answers
# 200 only on the leader; a node without PostgreSQL refuses at once. Quiet: every 5 s.
leader() { [ -n "${NODE:-}" ] && curl -fs -m 2 -o /dev/null "http://127.0.45.${NODE#n}:8008/primary"; }
# An agent's configuration turns the API server off; anything else serves it.
serving() { ! grep -q '^ *enable: false' "$conf" 2>/dev/null; }
case ${1:-} in
  agent) ! serving; exit ;;
  agent-or-leader) ! serving || leader; exit ;;
  here) serving && leader; exit ;;
  reconcile) ;;
  *) echo "usage: $0 reconcile|agent|agent-or-leader|here" >&2; exit 2 ;;
esac
exec 9>/run/platform-lapi.lock
flock -n 9 || exit 0
state=/var/lib/platform-peer/lapi
modes=/etc/platform/crowdsec
answers() {
  for _ in $(seq 30); do curl -fsS -m 5 -o /dev/null http://172.31.254.1:8080/health && return; sleep 2; done
  return 1
}
# use lapi|agent: install that configuration.
use() { cmp -s "$modes/$1.yaml.local" "$conf" || { cp "$modes/$1.yaml.local" "$conf.tmp" && mv -f "$conf.tmp" "$conf"; }; }

want=agent mode=agent
if leader; then want=here mode=lapi; fi
if [ "$(cat "$state" 2>/dev/null)" = "$want" ]; then
  if ! cmp -s "$modes/$mode.yaml.local" "$conf"; then
    # Settled, with a new configuration from ansible/roles/crowdsec (the database's address, say).
    use "$mode"
    systemctl restart crowdsec
  elif [ "$want" = here ]; then
    # A crowdsec that stopped (or skipped its start before Patroni answered) starts again.
    systemctl is-active --quiet crowdsec || systemctl start crowdsec
  fi
  exit 0
fi
echo "crowdsec LAPI: $(cat "$state" 2>/dev/null || echo unset) -> $want"
if [ "$want" = here ]; then
  systemctl stop crowdsec-lapi.service
  use lapi
  systemctl restart crowdsec
  answers || { echo "the LAPI does not answer on 172.31.254.1:8080" >&2; exit 1; }
else
  systemctl stop crowdsec-telegram-controller.service crowdsec-telegram-health.timer 2>/dev/null || true
  if serving; then systemctl stop crowdsec; fi
  use agent
  systemctl restart crowdsec-lapi.service
  answers || { echo "no LAPI through crowdsec-lapi.service" >&2; exit 1; }
  # The agent logs in at start: only once the LAPI answers.
  systemctl restart crowdsec
fi
echo "$want" >"$state.tmp" && mv -f "$state.tmp" "$state"
