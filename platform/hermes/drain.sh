#!/bin/sh
# Restart a Hermes agent without cutting off its work (ansible/roles/hermes, run on the node).
#   drain.sh restart <agent>  its gateway restarts in place once no turn, cron job or subagent of it
#                             runs (SIGUSR1, then its s6 supervisor); returns at once. Without a
#                             running gateway the container is restarted.
#   drain.sh stop <agent>     the same wait, but the gateway stays down (s6 run-once) so that the
#                             container can be restarted or recreated next; returns once it is down,
#                             or after 30 minutes with a warning (the caller then cuts the work off).
set -u
mode=$1 n=$2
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
