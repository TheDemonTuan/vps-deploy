#!/bin/sh
# Restart or recreate an Orca server without cutting off its work (ansible/roles/orca, run on the node).
#   drain.sh later <server>  returns at once; the systemd unit orca-drain-<server> then runs `cycle`,
#                            after this run (an `ops ansible` from the server is one of its agents).
#   drain.sh cycle <server>  waits until no agent of the server works or waits for a person and no
#                            terminal is open, on two checks a minute apart; then recreates the
#                            container if its Compose service changed, else restarts it. No time limit:
#                            `systemctl status orca-drain-<server>` says what it waits for.
set -u
mode=$1 n=$2
case $mode in
later)
  self=$(readlink -f "$0")
  # One pending unit is enough: it reads compose.yml only after its wait.
  systemctl is-active -q "orca-drain-$n" ||
    exec systemd-run -q --collect --unit="orca-drain-$n" --working-directory="${self%/*}" "$self" cycle "$n"
  exit 0
  ;;
cycle) ;;
*) echo "usage: drain.sh later|cycle <server>" >&2; exit 2 ;;
esac
# Idle: the server is down, or its agents are all done and no terminal is open. A CLI that does not
# answer (the server still starting) counts as busy.
idle() {
  [ "$(docker container inspect -f '{{.State.Running}}' "$n" 2>/dev/null)" = true ] || return 0
  agents=$(docker exec "$n" orca-ide agent list --json) && terminals=$(docker exec "$n" orca-ide terminal list --json) || return 1
  A=$agents T=$terminals python3 -c '
import json, os, sys
agents = [a for a in json.loads(os.environ["A"])["result"]["agents"] if a.get("state") != "done"]
terminals = json.loads(os.environ["T"])["result"]["terminals"]
if agents or terminals:
    print(f"waiting: {len(agents)} agents at work, {len(terminals)} terminals open", flush=True)
    sys.exit(1)'
}
quiet=0
while [ "$quiet" -lt 2 ]; do
  if idle; then quiet=$((quiet + 1)); else quiet=0; fi
  [ "$quiet" -lt 2 ] && sleep "${ORCA_DRAIN_INTERVAL:-60}"
done
want=$(docker compose config --hash "$n") && want=${want#* }
have=$(docker container inspect -f '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$n" 2>/dev/null)
[ "$want" = "$have" ] && exec docker restart "$n"
exec docker compose up -d "$n"
