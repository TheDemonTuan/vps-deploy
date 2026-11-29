#!/usr/bin/env bash
# Self-check for peer.sh's follower checks and alerts (bash platform/peer/peer.test.sh): a copy
# with its paths moved into a temporary directory, as replica n2 following n1 (writer and LAPI).
# Before each run the writer commits one more transaction, the relays mirror it and the followers
# apply it (unless $t/stuck), as on a node.
# shellcheck disable=SC2034 # once and alert are read inside check's eval
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir -p "$t/bin" "$t/vol" "$t/peer" "$t/run" "$t/sync" "$t/follow" "$t/metrics" "$t/etc" \
  "$t/relay/mc-hub-api/copy/ltx/0" "$t/relay/crowdsec/copy/ltx/0"
cp write-position.sh "$t/"
sed -e "s#/etc/platform#$t/etc#g; s#/var/lib/platform-peer#$t/peer#g; s#/var/lib/docker/volumes/mc-hub-api-data/_data#$t/vol#;
  s#/run/platform-peer#$t/run#g; s#/srv/platform-sync/litestream#$t/sync#g; s#/var/lib/crowdsec/follow#$t/follow#g;
  s#/var/lib/platform-relay#$t/relay#g; s#/var/lib/node-exporter#$t/metrics#; s#/opt/platform/edge/secrets#$t/etc#g" peer.sh >"$t/peer.sh"
printf 'NODE=n2\nNAME=n2-oci-sin2-arm-4c24g\nNODE_IP=10.0.0.2\nROLE=replica\nLEASE_URL=http://lease.invalid\nTELEGRAM_CHAT_ID=1\n' >"$t/etc/peer.env"
printf 'n1 10.0.0.1 ecdsa-sha2-nistp256 AAAAone\nn2 10.0.0.2 ecdsa-sha2-nistp256 AAAAtwo\n' >"$t/etc/nodes"
printf 'PRIMARY_SSH=10.0.0.1:22\n' >"$t/etc/litestream-primary.env"
echo token >"$t/etc/telegram-token"; echo key >"$t/etc/edge-node-key"; echo bouncer-key >"$t/etc/crowdsec-bouncer-key"
echo replica >"$t/vol/role"; echo n1 >"$t/peer/lapi"
echo 5000 >"$t/at"; printf '%016x\n' 5000 | tee "$t/vol/mc-hub.db-txid" >"$t/follow/crowdsec.db-txid"
cat >"$t/bin/curl" <<EOF
#!/usr/bin/env bash
cat >/dev/null
if [[ "\$*" == *lease.invalid* ]]; then
  if [ -e "$t/floor" ]; then echo '{"writer":"n1","epoch":7,"lapiGrant":false,"floor":{"epoch":7,"txid":"0000000000001388"}}'
  else echo '{"writer":"n1","epoch":0,"lapiGrant":false}'; fi
  exit
fi
if [[ "\${@: -1}" == http://172.31.254.1:7422* ]]; then
  printf '%s\n' "\$@" >"$t/appsec-argv"
  cat "$t/appsec-code" 2>/dev/null || echo 200
  exit 0
fi
n=\$((\$(cat "$t/sent" 2>/dev/null || echo 0) + 1)); echo "\$n" >"$t/sent"
{ echo "--- message \$n"; printf '%s\n' "\$@"; } >>"$t/telegram"
echo "{\"ok\":true,\"result\":{\"message_id\":\$n}}"
EOF
cat >"$t/bin/systemctl" <<EOF
#!/bin/sh
# A role switch runs while \$t/role-active exists.
if [ "\$1" = is-active ]; then [ -e "$t/role-active" ] || exit 3; fi
exit 0
EOF
printf '#!/bin/sh\nexit 0\n' >"$t/bin/docker"
chmod +x "$t/bin/"*
fail=0
run() {
  local at db
  at=$(($(cat "$t/at") + 1)); echo "$at" >"$t/at"
  for db in mc-hub-api crowdsec; do
    : >"$t/relay/$db/copy/ltx/0/$(printf '%016x-%016x' "$at" "$at").ltx"
    [ -e "$t/unreachable" ] || date +%s >"$t/relay/$db/at"
  done
  [ -e "$t/stuck" ] || printf '%016x\n' "$at" | tee "$t/vol/mc-hub.db-txid" >"$t/follow/crowdsec.db-txid"
  PATH="$t/bin:$PATH" bash "$t/peer.sh" >"$t/output" 2>&1
}
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; sed 's/^/     /' "$t/output" "$t/telegram" 2>/dev/null; fail=1; fi; }

run; run; run
check "followers that keep up with the relays raise nothing" '[ ! -e "$t/telegram" ] &&
  [ "$(cat "$t/peer/crowdsec_follower.fails")" = 0 ] && [ "$(cat "$t/peer/litestream_follower.fails")" = 0 ]'

touch "$t/stuck"; for _ in 1 2 3 4; do run; done
check "a stuck copy alerts once, in plain words with where to start" '[ "$(grep -c "^--- message" "$t/telegram")" = 2 ] &&
  grep -qx "parse_mode=HTML" "$t/telegram" && grep -q "n2-oci-sin2-arm-4c24g: CrowdSec ban database copy is behind" "$t/telegram" &&
  grep -q "litestream-crowdsec</code> on n2" "$t/telegram" && grep -q "ours is stuck at #5003" "$t/telegram" &&
  grep -q "n2-oci-sin2-arm-4c24g: mc-hub database copy is behind" "$t/telegram"'

rm "$t/stuck"; run; run
check "its recovery replies to that alert" '[ "$(grep -c "n2-oci-sin2-arm-4c24g: resolved after" "$t/telegram")" = 2 ] &&
  grep -qF "\"message_id\":1," "$t/telegram" && grep -qF "\"message_id\":2," "$t/telegram" &&
  [ ! -e "$t/peer/crowdsec_follower.alerted" ] && [ "$(grep -c "^--- message" "$t/telegram")" = 4 ]'

# The relays' last pass that reached the writer ages past 2 minutes.
touch "$t/unreachable"; for db in mc-hub-api crowdsec; do echo $(($(date +%s) - 121)) >"$t/relay/$db/at"; done; run; run
check "a relay that no longer reaches the writer alerts, naming the relay" '[ "$(grep -c "^--- message" "$t/telegram")" = 6 ] &&
  grep -q "the relay.s mirror of n1.s copy is missing or over 2 min old" "$t/telegram" &&
  grep -q "docker logs litestream-crowdsec-relay" "$t/telegram"'

# block <text> [<text>]: the recorded Telegram messages that contain both, whole.
block() {
  awk -v p="$1" -v q="${2:-$1}" '/^--- message/ { if (index(b, p) && index(b, q)) printf "%s", b; b = "" }
    { b = b $0 "\n" } END { if (index(b, p) && index(b, q)) printf "%s", b }' "$t/telegram"
}
waf="AppSec WAF is not checking requests"
# The relays reach the writer again, so the follower checks recover (their replies are not counted).
rm -f "$t/unreachable"; for db in mc-hub-api crowdsec; do date +%s >"$t/relay/$db/at"; done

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
exit $fail
