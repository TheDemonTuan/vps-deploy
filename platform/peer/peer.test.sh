#!/usr/bin/env bash
# Self-check for peer.sh's checks and alerts (bash platform/peer/peer.test.sh): a copy with its
# paths moved into a temporary directory, as replica n2 following the writer n1. Before each run
# the writer commits one more transaction, the relay mirrors it and the follower applies it
# (unless $t/stuck), as on a node. Last, n2 as the PostgreSQL leader ($t/cluster: Patroni's answer).
# shellcheck disable=SC2034 # once and alert are read inside check's eval
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir -p "$t/bin" "$t/vol" "$t/peer" "$t/run" "$t/sync" "$t/metrics" "$t/etc" "$t/pgbackups" \
  "$t/relay/mc-hub-api/copy/ltx/0"
cp write-position.sh "$t/"
sed -e "s#/etc/platform#$t/etc#g; s#/var/lib/platform-peer#$t/peer#g; s#/var/lib/docker/volumes/mc-hub-api-data/_data#$t/vol#;
  s#/run/platform-peer#$t/run#g; s#/srv/platform-sync/litestream#$t/sync#g; s#/var/lib/platform-postgres-backups#$t/pgbackups#g;
  s#/var/lib/platform-relay#$t/relay#g; s#/var/lib/node-exporter#$t/metrics#; s#/opt/platform/edge/secrets#$t/etc#g" peer.sh >"$t/peer.sh"
printf 'NODE=n2\nNAME=n2-oci-sin2-arm-4c24g\nNODE_IP=10.0.0.2\nROLE=replica\nLEASE_URL=http://lease.invalid\nTELEGRAM_CHAT_ID=1\n' >"$t/etc/peer.env"
printf 'n1 10.0.0.1 ecdsa-sha2-nistp256 AAAAone\nn2 10.0.0.2 ecdsa-sha2-nistp256 AAAAtwo\n' >"$t/etc/nodes"
printf 'PRIMARY_SSH=10.0.0.1:22\n' >"$t/etc/litestream-primary.env"
echo token >"$t/etc/telegram-token"; echo key >"$t/etc/edge-node-key"; echo bouncer-key >"$t/etc/crowdsec-bouncer-key"
echo replica >"$t/vol/role"
echo 5000 >"$t/at"; printf '%016x\n' 5000 >"$t/vol/mc-hub.db-txid"
cat >"$t/bin/curl" <<EOF
#!/usr/bin/env bash
cat >/dev/null
if [[ "\$*" == *lease.invalid* ]]; then
  # The edge's last health check (ms; now unless \$t/checked) and the node that watches it (n2
  # unless \$t/watch); an older Worker (\$t/nochecked) sends neither.
  edge=""
  [ -e "$t/nochecked" ] || edge=",\"checked\":\$(cat "$t/checked" 2>/dev/null || echo \$((\$(date +%s) * 1000))),\"watch\":\"\$(cat "$t/watch" 2>/dev/null || echo n2)\""
  if [ -e "$t/floor" ]; then echo "{\"writer\":\"n1\",\"epoch\":7,\"floor\":{\"epoch\":7,\"txid\":\"0000000000001388\"}\$edge}"
  else echo "{\"writer\":\"n1\",\"epoch\":0\$edge}"; fi
  exit
fi
if [[ "\$*" == *127.0.45.2:8008/cluster* ]]; then
  cat "$t/cluster" 2>/dev/null || exit 7
  exit
fi
if [[ "\${@: -1}" == http://172.31.254.1:7422* ]]; then
  printf '%s\n' "\$@" >"$t/appsec-argv"
  cat "$t/appsec-code" 2>/dev/null || echo 200
  exit 0
fi
if [ -e "$t/no-receipt" ]; then echo '{"ok":false}'; exit 0; fi
n=\$((\$(cat "$t/sent" 2>/dev/null || echo 0) + 1)); echo "\$n" >"$t/sent"
{ echo "--- message \$n"; printf '%s\n' "\$@"; } >>"$t/telegram"
echo "{\"ok\":true,\"result\":{\"message_id\":\$n}}"
EOF
cat >"$t/bin/systemctl" <<EOF
#!/bin/sh
# A role switch runs while \$t/role-active exists; the controller runs once started.
if [ "\$1" = is-active ]; then case "\$*" in *crowdsec-telegram*) exit 0 ;; esac; [ -e "$t/role-active" ] || exit 3; fi
exit 0
EOF
printf '#!/bin/sh\nexit 0\n' >"$t/bin/docker"
chmod +x "$t/bin/"*
fail=0
run() {
  local at
  at=$(($(cat "$t/at") + 1)); echo "$at" >"$t/at"
  : >"$t/relay/mc-hub-api/copy/ltx/0/$(printf '%016x-%016x' "$at" "$at").ltx"
  [ -e "$t/unreachable" ] || date +%s >"$t/relay/mc-hub-api/at"
  [ -e "$t/stuck" ] || printf '%016x\n' "$at" >"$t/vol/mc-hub.db-txid"
  PATH="$t/bin:$PATH" bash "$t/peer.sh" >"$t/output" 2>&1
}
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; sed 's/^/     /' "$t/output" "$t/telegram" 2>/dev/null; fail=1; fi; }

run; run; run
check "a follower that keeps up with the relay raises nothing" '[ ! -e "$t/telegram" ] &&
  [ "$(cat "$t/peer/litestream_follower.fails")" = 0 ]'

touch "$t/stuck" "$t/no-receipt"; run; run; run
check 'a send without a receipt must retry' '[ ! -e "$t/peer/litestream_follower.alerted" ] && grep -q "telegram failed" "$t/output"'
rm "$t/no-receipt"; run; run
check "a stuck copy alerts once, in plain words with where to start" '[ "$(grep -c "^--- message" "$t/telegram")" = 1 ] &&
  grep -qx "parse_mode=HTML" "$t/telegram" && grep -q "n2-oci-sin2-arm-4c24g: mc-hub database copy is behind" "$t/telegram" &&
  grep -q "litestream</code> on n2" "$t/telegram" && grep -q "ours is stuck at #5003" "$t/telegram"'

rm "$t/stuck"; touch "$t/no-receipt"; run
check 'a failed recovery send keeps the incident open' '[ -s "$t/peer/litestream_follower.alerted" ]'
rm "$t/no-receipt"; run; run
check "its recovery replies to that alert" '[ "$(grep -c "n2-oci-sin2-arm-4c24g: resolved after" "$t/telegram")" = 1 ] &&
  grep -qF "\"message_id\":1," "$t/telegram" &&
  [ ! -e "$t/peer/litestream_follower.alerted" ] && [ "$(grep -c "^--- message" "$t/telegram")" = 2 ]'

# The relay's last pass that reached the writer ages past 2 minutes.
touch "$t/unreachable"; echo $(($(date +%s) - 121)) >"$t/relay/mc-hub-api/at"; run; run
check "a relay that no longer reaches the writer alerts, naming the relay" '[ "$(grep -c "^--- message" "$t/telegram")" = 3 ] &&
  grep -q "the relay.s mirror of n1.s copy is missing or over 2 min old" "$t/telegram" &&
  grep -q "docker logs litestream-relay" "$t/telegram"'

# block <text> [<text>]: the recorded Telegram messages that contain both, whole.
block() {
  awk -v p="$1" -v q="${2:-$1}" '/^--- message/ { if (index(b, p) && index(b, q)) printf "%s", b; b = "" }
    { b = b $0 "\n" } END { if (index(b, p) && index(b, q)) printf "%s", b }' "$t/telegram"
}
waf="AppSec WAF is not checking requests"
# The relay reaches the writer again, so the follower check recovers (its reply is not counted).
rm -f "$t/unreachable"; date +%s >"$t/relay/mc-hub-api/at"

echo 401 >"$t/appsec-code"; run
once=$(block "$waf" | grep -c "^--- message")
run
check "a refused AppSec key alerts after two runs, not one" '[ "$once" = 0 ] &&
  [ "$(block "$waf" | grep -c "^--- message")" = 1 ] && block "$waf" | grep -q "HTTP 401" &&
  block "$waf" | grep -qF "Unauthorized request|Error checking auth" &&
  grep -qx "platform_appsec_ok 0" "$t/metrics/platform.prom"'

check "the key never appears on a command line" '[ -s "$t/appsec-argv" ] && grep -qx -- "-K" "$t/appsec-argv" &&
  ! grep -q "bouncer-key" "$t/telegram" "$t/appsec-argv"'

alert=$(block "$waf" "HTTP 401" | sed -n "s/^--- message //p")
rm "$t/appsec-code"; run
check "its recovery replies to that alert" '[ -n "$alert" ] && [ "$(block "$waf" ": resolved" | grep -c "^--- message")" = 1 ] &&
  block "$waf" ": resolved" | grep -qF "\"message_id\":$alert," &&
  grep -qx "platform_appsec_ok 1" "$t/metrics/platform.prom"'

echo 000 >"$t/appsec-code"; for _ in 1 2 3 4; do run; done
check "an AppSec that does not answer waits out a LAPI move (5 runs)" '! block "$waf" "does not answer" | grep -q . &&
  { run; block "$waf" "does not answer" | grep -q "AppSec does not answer on 172.31.254.1:7422"; }'

quorum="outside the write quorum"
# AppSec answers again (its recovery reply is not counted); the relays stay fresh.
rm -f "$t/appsec-code"; run
check "no floor, no quorum check" '! block "$quorum" | grep -q . &&
  [ "$(cat "$t/peer/write_quorum.fails" 2>/dev/null || echo 0)" = 0 ]'

touch "$t/floor"; rm -f "$t/vol/write-quorum.json"; run; run
check "a replica without the quorum key alerts after two runs" '[ "$(block "$quorum" | grep -c "^--- message")" = 1 ] &&
  block "$quorum" | grep -q "write-quorum.json" && block "$quorum" | grep -q "role.sh enable-quorum"'

alert=$(block "$quorum" "no write-quorum.json" | sed -n "s/^--- message //p")
touch "$t/vol/write-quorum.json"; run
check "its recovery replies to that alert" '[ -n "$alert" ] && [ "$(block "$quorum" ": resolved" | grep -c "^--- message")" = 1 ] &&
  block "$quorum" ": resolved" | grep -qF "\"message_id\":$alert,"'

rm "$t/vol/write-quorum.json"; touch "$t/role-active"; run; run; run
check "a running role switch is not counted" '[ "$(block "$quorum" | grep -c "^--- message")" = 2 ] &&
  [ "$(cat "$t/peer/write_quorum.fails")" = 0 ]'
rm "$t/role-active"

# n2 leads PostgreSQL, n1 its synchronous standby; the LAPI and a fresh dump are here.
pg="PostgreSQL leader has no synchronous standby"; lapi="CrowdSec LAPI is not on the PostgreSQL leader"
mkdir -p "$t/etc/postgres"; : >"$t/vol/write-quorum.json"; echo x >"$t/etc/postgres/patroni.yml"
date +%s >"$t/pgbackups/ok"; echo here >"$t/peer/lapi"
cluster() { printf '{"members":[{"name":"n2","role":"leader","state":"running"},{"name":"n1","role":"%s","state":"streaming"}]}\n' "$1" >"$t/cluster"; }
cluster sync_standby; run
check "a leader with its synchronous standby, a fresh dump and the LAPI raises nothing" '! block "PostgreSQL" | grep -q . &&
  (for k in postgres postgres_standby postgres_backup crowdsec_lapi; do [ "$(cat "$t/peer/$k.fails")" = 0 ] || exit 1; done)'

cluster replica; run; run
check "a standby out of sync alerts after three runs, not two" '! block "$pg" | grep -q . &&
  { run; block "$pg" | grep -q "\"role\":\"replica\"" && block "$pg" | grep -q "patronictl list"; }'

cluster sync_standby; echo agent >"$t/peer/lapi"; for _ in 1 2 3 4; do run; done
check "a LAPI that does not follow the leader alerts after five runs" '! block "$lapi" | grep -q . &&
  { run; block "$lapi" | grep -q "this node.s LAPI state is agent"; }'

# The edge's own health checks: the lease's checked (ms) and watch (the one node that alerts).
edge="edge health checks stopped"
stale() { echo $((($(date +%s) - 200) * 1000)) >"$t/checked"; }
touch "$t/nochecked"; stale; touch -d @0 "$t/peer/edge_checks.fails"; run; run
check "a lease without checked (an older Worker) raises nothing, and the check does not run" '! block "$edge" | grep -q . &&
  [ "$(stat -c %Y "$t/peer/edge_checks.fails")" = 0 ]'

rm "$t/nochecked"; echo n1 >"$t/watch"; run; run
watched=$(block "$edge" | grep -c "^--- message")
rm "$t/watch"; run; run
check "edge checks older than 3 min alert once, only on the watching node" '[ "$watched" = 0 ] &&
  [ "$(block "$edge" | grep -c "^--- message")" = 1 ] && block "$edge" | grep -q "Workers Logs" &&
  block "$edge" | grep -q "none has reported for 3 min"'

alert=$(block "$edge" | sed -n "s/^--- message //p")
rm "$t/checked"; run
check "its recovery replies to that alert" '[ -n "$alert" ] && [ "$(block "$edge" ": resolved" | grep -c "^--- message")" = 1 ] &&
  block "$edge" ": resolved" | grep -qF "\"message_id\":$alert,"'

stale; run; echo n1 >"$t/watch"; run
check "an alert here clears once another node watches, so the next one is raised again" '[ "$(block "$edge" ": resolved" | grep -c "^--- message")" = 2 ] &&
  block "$edge" ": resolved" | grep -q "n1 watches" && [ ! -e "$t/peer/edge_checks.alerted" ]'
exit $fail
