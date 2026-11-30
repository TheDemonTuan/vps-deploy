#!/bin/sh
# Restart a Hermes agent without cutting off its work (ansible/roles/hermes, run on the node).
#   drain.sh restart <agent>  its gateway restarts in place once no turn, cron job or subagent of it
#                             runs (SIGUSR1, then its s6 supervisor); returns at once. Without a
#                             running gateway the container is restarted.
#   drain.sh stop <agent>     the same wait, but the gateway stays down (s6 run-once) so that the
#                             container can be restarted or recreated next; returns once it is down,
#                             or after 30 minutes with a warning (the caller then cuts the work off).
#   drain.sh later <agent>    for the agent running this deploy (ops ansible): returns at once; the
#                             systemd unit hermes-drain-<agent> then runs `cycle`, after the run and its turn.
#   drain.sh cycle <agent>    `stop`, then recreates the container if its Compose service changed, else restarts it.
set -u
mode=$1 n=$2
case $mode in
later)
  self=$(readlink -f "$0")
  # One pending unit is enough: it reads compose.yml only after its wait.
  systemctl is-active -q "hermes-drain-$n" ||
    exec systemd-run -q --collect --unit="hermes-drain-$n" --working-directory="${self%/*}" "$self" cycle "$n"
  exit 0
  ;;
cycle)
  "$0" stop "$n"
  want=$(docker compose config --hash "$n") && want=${want#* }
  have=$(docker container inspect -f '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$n")
  [ "$want" = "$have" ] && exec docker restart "$n"
  exec docker compose up -d "$n"
  ;;
esac
slot=/run/hermes-service/gateway-default
pid=$(docker exec -u hermes "$n" sed -n 's/.*"pid": \([0-9]*\).*/\1/p' /opt/data/gateway.pid 2>/dev/null)
if [ -z "$pid" ]; then
  [ "$mode" = restart ] && exec docker restart "$n"
  exit 0
fi
[ "$mode" = stop ] && docker exec -u hermes "$n" /command/s6-svc -O "$slot"
if ! docker exec -u hermes "$n" sh -c 'kill -USR1 "$1"' _ "$pid"; then
  [ "$mode" = restart ] && exec docker restart "$n"
  exit 0
fi
[ "$mode" = stop ] || exit 0
docker exec -u hermes "$n" /command/s6-svwait -D -t 1800000 "$slot" || echo "$n: still busy after 30 minutes" >&2
