#!/usr/bin/env bash
# platform-peer: runs every minute on each edge node (platform-peer.timer). It reaches the other
# nodes only through their read-only SFTP (platform/sync, by way of the relays) and through the edge.
# 1. Renews this node's edge lease (cloudflare/edge-lb) with its replication position and, when
#    the lease's writer no longer matches this node's database role (or a replica follows another
#    node), starts platform-role.service (role.sh) to switch it. First, so a slow check cannot
#    starve it. It also keeps mc-hub-api's writer-lease file: touched while the lease names this
#    node as the primary, aged at once when another node holds it; a primary takes no writes once
#    the file is 150 s old, so a writer cut off from the lease stops before the edge (3 minutes)
#    may give it to another node. The edge checks every
#    node's sites itself (cron) and alerts; this node alerts after two failed renewals. Once the
#    lease carries a floor (the fleet confirms writes), it alerts when this node lacks the write
#    quorum key (write-quorum.json).
# 2. On the writer: the R2 mirror runs only while the lease confirms this node, and the day's
#    database backup goes to /data/backups (the mirror copies it to R2) and to OCI Object Storage.
#    On the LAPI node (the PostgreSQL leader, platform/crowdsec/lapi.sh), the CrowdSec controller
#    (Telegram bot, Cloudflare edge list).
# 3. On the other nodes, checks that the Litestream follower (mc-hub-api's database) keeps up.
#    Telegram after two bad runs in a row (explain: what the check guards, its impact, where to
#    start, the fleet's writer), and a reply to that message when it recovers, with how long it lasted.
# 4. On every node, that its CrowdSec AppSec accepts Traefik's bouncer key (a 401 lets every
#    request through uninspected).
# 5. On the database nodes (platform/postgres), that Patroni answers, the leader has a synchronous
#    standby and a dump from the last day, and the LAPI is where the leader is; on the etcd nodes,
#    that etcd answers.
# CrowdSec shares bans through its one LAPI (roles/crowdsec), not here.
# /etc/platform/peer.env: NODE (edge id), NAME (host id, in alerts), NODE_IP, ROLE (primary|replica before any failover), LEASE_URL,
# TELEGRAM_CHAT_ID. /etc/platform/nodes: "<id> <ip> <ecdsa host key>" per edge node (ansible).
# /etc/platform/telegram-token: bot token, /etc/platform/edge-node-key: the Worker's NODE_KEY,
# /etc/platform/oci-backup-url: a write-only pre-authenticated request for the OCI bucket, ending
# in /o/ (all root 0600).
set -uo pipefail
export LC_ALL=C
. /etc/platform/peer.env
state=/var/lib/platform-peer
volume=/var/lib/docker/volumes/mc-hub-api-data/_data
. "$(dirname "$0")/write-position.sh"
peers=$(awk -v me="$NODE" '!/^#/ && NF >= 2 && $1 != me {print $1, $2}' /etc/platform/nodes)

esc() { sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g' <<<"$1"; }
# A Litestream position (16 hex digits) as the transaction number.
tx() { if [[ ${1:-} =~ ^[0-9a-f]{16}$ ]]; then printf '#%d' "$((16#$1))"; else printf none; fi; }

# notify <html> [<message id>]: a Telegram message, a reply to that one when given. Prints the new
# message's id.
notify() {
  local reply=()
  [[ ${2:-} =~ ^[0-9]+$ ]] && reply=(--data-urlencode "reply_parameters={\"message_id\":$2,\"allow_sending_without_reply\":true}")
  # The token goes through curl's config on stdin, never on a command line.
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$(cat /etc/platform/telegram-token)" |
    curl -fsS -m 15 -K - --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" -d parse_mode=HTML --data-urlencode "text=$1" "${reply[@]}" |
    jq -er 'select(.ok == true) | .result.message_id | select(type == "number" and . > 0 and . == floor)' || {
      echo "telegram failed: $1" >&2
      return 1
    }
}

# explain <check>: sets title, what (the check in plain words), impact and look (where to start)
# for whoever reads the alert.
explain() {
  look="sudo journalctl -u platform-peer -n 30"
  case $1 in
    "edge lease")
      title="cannot renew its edge lease"
      what="Every minute $NODE renews its lease with the Cloudflare edge (edge-lb Worker), which names the writer; the last two renewals failed."
      impact="A writer stops taking writes 150 s after its last renewal and the edge hands writing to a current replica after 3 min. A replica is read last and never promoted." ;;
    "edge checks")
      title="edge health checks stopped"
      what="The edge-lb Worker checks every node from its cron and three Durable Objects (apac, enam, weur); none has reported for $((${quiet:-0} / 60)) min."
      impact="Down nodes are no longer noticed (a read still moves to another node when its own fails), stale marks expire, and nothing fails over automatically, not even a writer that stops renewing."
      look="gh workflow run edge-lb.yml --ref main -f operation=survey; then edge-lb's Workers Logs (dashboard)" ;;
    "crowdsec lapi")
      title="CrowdSec LAPI is not on the PostgreSQL leader"
      what="The fleet's one CrowdSec LAPI runs on the PostgreSQL leader, ${leader:-unknown}, and follows it within seconds (platform-lapi.timer); $NODE has not settled for 5 min."
      impact="Until it settles the fleet may have no LAPI: no new bans or unbans; the bouncers keep the bans they hold."
      look="sudo journalctl -u platform-lapi -n 50" ;;
    "write quorum")
      title="outside the write quorum"
      what="The writer, $writer, acknowledges a write only once another node holds it; the edge asks every node's /api/_replication. $NODE has no write quorum key, so it answers 404 and confirms nothing."
      impact="Writes still confirm through the other replicas, but the edge never promotes $NODE, and with every replica like this all writes fail (503 WRITE_NOT_CONFIRMED)."
      look="sudo /opt/platform/peer/role.sh enable-quorum   # on a replica (platform/README.md, Failover)" ;;
    "daily backup")
      title="daily database backup failed"
      what="The writer, $NODE, keeps one copy of mc-hub-api's database a day (VACUUM INTO), which then goes to R2 and OCI."
      impact="No restore point for today yet; earlier days stay in /data/backups, R2 and OCI. Retried every minute." ;;
    "writer sync")
      title="mc-hub writer cannot prove replication"
      what="The local replication socket must seal a transaction. A new writer must also confirm its new epoch on another node."
      impact="Reads may still work but writes can fail or another failover may be blocked. Never lower the durable floor."
      look="sudo docker logs --tail 50 litestream" ;;
    "r2 mirror")
      title="mc-hub R2 backup is not current"
      what="The writer needs a recent successful copy of both the replication files and the daily backup directory."
      impact="Local copies may still be healthy; do not rely on the R2 restore point until checked."
      look="sudo docker logs --tail 50 litestream-mirror" ;;
    "oci backup")
      title="OCI backup upload failed"
      what="Today's backup is on $NODE, but its upload to OCI Object Storage (the copy outside Cloudflare) failed."
      impact="Only today's copy outside Cloudflare is missing. Retried every minute; an expired pre-authenticated request URL fails every time." ;;
    "crowdsec controller")
      title="CrowdSec controller is not running"
      what="The controller runs on the LAPI node, $NODE: ban messages and unban buttons in this chat, and the Cloudflare edge ban list."
      impact="Bans still block on every node, but no ban messages arrive and the Cloudflare edge list stops following bans and unbans."
      look="sudo journalctl -u crowdsec-telegram-controller -n 50" ;;
    "litestream follower")
      title="mc-hub database copy is behind"
      what="$NODE follows the writer $writer's mc-hub-api database over SFTP. If every replica reports this, the cause is on $writer."
      impact="The edge reads from $NODE last and will not promote it; pages served from $NODE may show older data."
      look="sudo docker logs --tail 50 litestream" ;;
    "postgres")
      title="PostgreSQL (Patroni) does not answer"
      what="$NODE holds a copy of the fleet's PostgreSQL (CLIProxyAPI Home, the CrowdSec LAPI); its Patroni did not answer on its mesh address, or named no leader."
      impact="A lost leader is replaced by the other node within half a minute; a lost standby leaves every write on the leader's copy alone until it is back."
      look="sudo docker logs --tail 50 postgres; sudo docker exec postgres patronictl list" ;;
    "postgres standby")
      title="PostgreSQL leader has no synchronous standby"
      what="The leader, $NODE, confirms a write once its standby holds it too; no standby streams in sync now."
      impact="Writes still succeed but live on $NODE alone: losing it now loses them, and no other node can take over."
      look="sudo docker exec postgres patronictl list; sudo docker logs --tail 50 postgres (here and on the standby)" ;;
    "postgres backup")
      title="PostgreSQL daily dump is late"
      what="The leader, $NODE, dumps each database once a UTC day here and to OCI Object Storage (postgres-backup.timer, hourly)."
      impact="No restore point from the last day; the standby still holds every write."
      look="sudo journalctl -u postgres-backup -n 30" ;;
    "etcd")
      title="etcd does not answer"
      what="etcd on $NODE is one of the three votes that let Patroni keep or move the PostgreSQL leader."
      impact="None while the other two agree; without two of them no failover happens, and the leader keeps writing only while it reaches its standby."
      look="sudo docker logs --tail 50 etcd" ;;
    "crowdsec appsec")
      title="AppSec WAF is not checking requests"
      what="Traefik on $NODE sends every request to CrowdSec AppSec (172.31.254.1:7422) for its virtual-patching and CRS rules; a check with Traefik's own bouncer key was not answered."
      impact="Requests still reach the apps (crowdsecAppsecFailureBlock: false) but the WAF inspects none of them on $NODE; IP bans still apply."
      look="sudo grep -E 'Unauthorized request|Error checking auth' /var/log/crowdsec.log | tail" ;;
    *) title=$1 what="" impact="unknown" ;;
  esac
}

# report <check> ok|fail <detail> [<failed runs in a row before alerting, default 2>]
report() {
  local key fails since sent
  key=$(printf '%s' "$1" | tr -c 'A-Za-z0-9._-' _)
  fails=$(cat "$state/$key.fails" 2>/dev/null || echo 0)
  if [ "$2" = ok ]; then
    if [ -e "$state/$key.alerted" ]; then
      read -r since sent <"$state/$key.alerted"
      explain "$1"
      notify "✅ <b>$NAME: resolved${since:+ after $((($(date +%s) - since + 59) / 60)) min}</b> · $title
<b>Now:</b> $(esc "$3")" "${sent:-}" >/dev/null && rm -f "$state/$key.alerted"
    fi
    echo 0 >"$state/$key.fails"
    return
  fi
  fails=$((fails + 1))
  echo "$fails" >"$state/$key.fails"
  [ "$fails" -gt 1 ] || date +%s >"$state/$key.since"
  echo "check failed ($fails): $1: $3" >&2
  if [ "$fails" -ge "${4:-2}" ] && [ ! -e "$state/$key.alerted" ]; then
    explain "$1"
    since=$(cat "$state/$key.since" 2>/dev/null || date +%s)
    sent=$(notify "🔴 <b>$NAME: $title</b>
$what
<b>Impact:</b> $impact
<b>Start with:</b> <code>$look</code> on $NODE
<b>Seen:</b> $(esc "$3")
<i>Writer $writer · checked every minute; a ✅ reply follows when it clears.</i>") || return 1
    [[ $sent =~ ^[1-9][0-9]*$ ]] && echo "$since $sent" >"$state/$key.alerted"
  fi
}

# --- 1. Lease
role=$(cat "$volume/role" 2>/dev/null || echo "$ROLE")
# When this node's database was last known current (unix seconds): now on the primary, the last
# good follower check on a replica. The edge reads a stale replica last and promotes only a
# replica that was current when the writer was last seen healthy.
synced=$(date +%s)
[ "$role" = primary ] || synced=$(cat "$state/synced" 2>/dev/null || echo 0)
# Litestream position (16 hex digits): the primary's newest LTX, a replica's follower. The edge
# promotes only a replica (nearly) as far as the writer's last report.
if [ "$role" = primary ]; then
  txid=$(ls -1 /srv/platform-sync/litestream/mc-hub-api/ltx/*/*.ltx 2>/dev/null | sed -n 's/.*-\([0-9a-f]\{16\}\)\.ltx$/\1/p' | sort | tail -1)
else
  txid=$(tr -d '\n' <"$volume/mc-hub.db-txid" 2>/dev/null)
fi
[[ $txid =~ ^[0-9a-f]{16}$ ]] || txid=""
renewed=0 writer=$(cat "$state/writer" 2>/dev/null || echo unknown)
proof=$(position) || proof=null
if lease=$(printf 'header = "Authorization: Bearer %s"\n' "$(cat /etc/platform/edge-node-key)" |
  curl -fsS -m 20 -K - -H 'content-type: application/json' -d "{\"op\":\"beat\",\"synced\":$synced,\"position\":$proof${txid:+,\"txid\":\"$txid\"}}" "$LEASE_URL") &&
  writer=$(jq -er '.writer' <<<"$lease"); then
  renewed=1
  printf '%s\n' "$lease" >"$state/lease.tmp" && mv -f "$state/lease.tmp" "$state/lease" || exit 1
  echo "$writer" >"$state/writer"
  report "edge lease" ok "writer $writer"
  # The edge's own health checks (cloudflare/edge-lb): checked is its voters' last report (ms),
  # watch the one node that alerts, so the fleet sends one message. An older Worker sends neither;
  # an alert raised here clears once another node watches, so the next stop is raised again.
  checked=$(jq -r '.checked // empty | floor' <<<"$lease" 2>/dev/null)
  if [[ $checked =~ ^[0-9]+$ ]]; then
    watch=$(jq -r '.watch // empty' <<<"$lease")
    quiet=$(($(date +%s) - checked / 1000))
    if [ "$watch" != "$NODE" ]; then
      report "edge checks" ok "${watch:-no node} watches the edge's checks"
    elif [ "$quiet" -gt 180 ]; then
      # 1: the 3 minutes have passed already.
      report "edge checks" fail "no check from any voter since $(date -u -d "@$((checked / 1000))" '+%F %H:%M') UTC" 1
    else
      report "edge checks" ok "the last check was $quiet s ago"
    fi
  fi
fi
writer_ip=$(awk -v n="$writer" '$1 == n {print $2}' /etc/platform/nodes)
followed=$(sed -n 's/^PRIMARY_SSH=\(.*\):22$/\1/p' /etc/platform/litestream-primary.env 2>/dev/null)
if [ "$renewed" = 1 ]; then
  # A failed renewal leaves the file to age. A node the lease just named becomes primary through
  # role.sh, which touches the file itself.
  if [ "$writer" = "$NODE" ]; then
    if [ "$role" = primary ] && [ ! -e "$state/promoting" ]; then touch "$volume/writer-lease"; fi
  elif [ "$role" = primary ] || [ -e "$volume/writer-lease" ]; then
    touch -d @0 "$volume/writer-lease"
  fi
  # role.sh leaves stopped-apps behind when a step-down did not finish: run it again.
  if { [ "$writer" = "$NODE" ] && [ "$role" != primary ]; } || { [ "$writer" != "$NODE" ] && [ "$role" = primary ]; } ||
    { [ "$writer" != "$NODE" ] && [ "$writer_ip" != "$followed" ]; } || [ -e "$state/stopped-apps" ] || [ -e "$state/promoting" ] ||
    { [ -f "$volume/write-quorum.json" ] && [ "$writer" != "$NODE" ] && [ "$(jq -r '.epoch' <<<"$lease")" != "$(cat "$volume/follower-epoch" 2>/dev/null)" ]; }; then
    echo "lease writer $writer, this node $role following ${followed:-nothing}: switching" >&2
    systemctl start --no-block platform-role.service
  fi
  # Once the writer confirmed a write (the lease carries its floor), every node needs the quorum key:
  # without it a replica confirms nothing and is never promoted (role.sh enable-quorum; ansible's
  # peer role runs it on a node that joins later). Not while a role switch runs: it holds the lock.
  if jq -e '.floor != null' <<<"$lease" >/dev/null 2>&1; then
    if [ -e "$volume/write-quorum.json" ]; then
      report "write quorum" ok "$NODE holds the write quorum key"
    elif ! systemctl is-active --quiet platform-role.service; then
      report "write quorum" fail "the lease confirms writes, but $NODE has no write-quorum.json in mc-hub-api's volume"
    fi
  fi
else
  report "edge lease" fail "the edge did not answer or refused the renewal"
fi

# --- 2. Writer duties
# role.sh validated the previous floor before publishing this epoch. Seal the new baseline even
# if the API cannot restart. Only the normal edge confirmation from a second copy can advance it.
writer_sync() {
  local epoch sealed id status
  epoch=$(cat "$volume/writer-epoch") || return 1
  [[ $epoch =~ ^[0-9]{1,15}$ && $epoch = "$(jq -er .epoch <<<"$lease")" ]] || return 1
  sealed=$(curl -fsS -m 5 --unix-socket "$volume/litestream.sock" -H 'content-type: application/json' \
    -d '{"path":"/data/mc-hub.db","wait":true,"timeout":3}' http://litestream/sync) || return 1
  id=$(jq -er 'select((.txid|type) == "number" and (.replicated_txid|type) == "number" and .txid > 0 and .txid < 9007199254740992 and .replicated_txid >= .txid) | .txid' <<<"$sealed") || return 1
  [[ $id =~ ^[1-9][0-9]*$ ]] || return 1
  if jq -e '.floor.epoch == .epoch' <<<"$lease" >/dev/null; then return 0; fi
  [[ $(cat "$volume/writer-epoch") = "$epoch" && $(cat "$volume/role") = primary ]] || return 1
  status=$(jq -er '.key | select(test("^[a-f0-9]{64}$")) | "header = \"Authorization: Bearer \(.)\""' "$volume/write-quorum.json" |
    curl -fsS -m 7 -K - -H 'content-type: application/json' -o /dev/null -w '%{http_code}' \
      -d "{\"op\":\"confirm\",\"epoch\":$epoch,\"txid\":\"$(printf '%016x' "$id")\"}" "$LEASE_URL") || return 1
  [ "$status" = 204 ]
}
if [ "$role" = primary ]; then
  confirmed=0
  [ "$renewed" = 1 ] && [ "$writer" = "$NODE" ] && confirmed=1
  # The mirror (platform/litestream, restart "no") runs only here: an old primary back from a
  # reboot, or cut off from the lease, would otherwise replace the writer's R2 copy with its own.
  # Three failed renewals in a row (the edge's 3-minute lease) stop it as well.
  mirror=$(docker inspect -f '{{.State.Running}}' litestream-mirror 2>/dev/null)
  if [ "$confirmed" = 1 ]; then
    [ "$mirror" = true ] || docker start litestream-mirror >/dev/null || echo "litestream-mirror did not start" >&2
    health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' litestream-mirror 2>/dev/null)
    case $health in
      healthy) report "r2 mirror" ok "both copies are current" ;;
      starting) : ;;
      *) report "r2 mirror" fail "mirror health: ${health:-unknown}" 3 ;;
    esac
    if [ -s "$volume/write-quorum.json" ] && jq -e '.floor != null' <<<"$lease" >/dev/null; then
      if writer_sync; then
        report "writer sync" ok "replication sealed and epoch confirmed"
      else
        report "writer sync" fail "check the writer epoch, local sync socket and follower confirmation" 3
      fi
    fi
  elif [ "$mirror" = true ] && { [ "$renewed" = 1 ] || [ "$(cat "$state/edge_lease.fails")" -ge 3 ]; }; then
    docker stop litestream-mirror >/dev/null
  fi
  # A consistent copy per UTC day (VACUUM INTO), 14 kept here; R2 keeps every one (rclone copy).
  backup=daily-$(date -u +%F).db
  if [ "$confirmed" = 1 ] && [ ! -e "$volume/backups/$backup" ]; then
    app=$(docker ps --format '{{.Names}}' | grep -m1 -E '^mc-hub-api-(blue|green)$')
    rm -f "$volume/backups/.$backup"
    if [ -n "$app" ] && timeout 30 docker exec "$app" /app/mc-hub-api backup "/data/backups/.$backup" >/dev/null &&
      mv "$volume/backups/.$backup" "$volume/backups/$backup"; then
      find "$volume/backups" -maxdepth 1 -type f \( -name 'daily-*.db' -o -name 'pre-release-*.db' \) -mtime +14 -delete
      report "daily backup" ok "$backup"
    else
      rm -f "$volume/backups/.$backup"
      report "daily backup" fail "${app:-no mc-hub-api container}: backup failed"
    fi
  elif [ "$confirmed" = 1 ] && [ "$(cat "$state/oci-backup" 2>/dev/null)" != "$backup" ]; then
    # A copy off Cloudflare, once a day in a later run than the backup (both would not fit
    # TimeoutStartSec). The URL can only write, never read, list or delete, and the bucket's
    # versioning keeps what an overwrite replaces. It stays off the command line.
    if printf 'url = "%s%s"\n' "$(cat /etc/platform/oci-backup-url)" "$backup" |
      curl -fsS -m 20 -o /dev/null -K - -T "$volume/backups/$backup"; then
      echo "$backup" >"$state/oci-backup"
      report "oci backup" ok "$backup"
    else
      report "oci backup" fail "upload of $backup failed"
    fi
  fi
fi

# The CrowdSec controller (Telegram bot, ban notifications, Cloudflare edge list) runs on the LAPI
# node only: platform/crowdsec/lapi.sh keeps the LAPI on the PostgreSQL leader and stops the
# controller when the LAPI leaves; two would fight over the bot and the list. It is not enabled at
# boot (ansible/roles/crowdsec/tasks/controller.yml).
ctl=(crowdsec-telegram-controller.service crowdsec-telegram-health.timer)
if [ "$(cat "$state/lapi" 2>/dev/null)" = here ]; then
  if systemctl start crowdsec && systemctl start "${ctl[@]}" && systemctl is-active --quiet "${ctl[0]}"; then
    report "crowdsec controller" ok running
  else
    report "crowdsec controller" fail "did not start"
  fi
else
  systemctl stop "${ctl[@]}" 2>/dev/null || true
  # Not its node any more: an alert raised while it was clears here.
  report "crowdsec controller" ok "not the LAPI node; the controller runs there"
fi

# --- 3. Followers
lag=""
[ "$role" = primary ] && lag=0
# newest <db>: the mirror's position (its highest LTX end txid on any level); nothing when the
# relay has not reached the node it mirrors for 2 minutes.
newest() {
  local at
  at=$(cat "/var/lib/platform-relay/$1/at" 2>/dev/null)
  [[ $at =~ ^[0-9]+$ ]] && (( $(date +%s) - at < 120 )) || return 0
  find "/var/lib/platform-relay/$1/copy/ltx" -mindepth 2 -maxdepth 2 -name '*.ltx' -printf '%f\n' 2>/dev/null |
    sed -n 's/.*-\([0-9a-f]\{16\}\)\.ltx$/\1/p' | sort | tail -1
}
if [ -n "$writer_ip" ] && [ "$writer" != "$NODE" ]; then
  # Each follower reads only its relay's local mirror of the writer's copy (platform/sync/
  # relay.sh), so ours can only trail it; ahead means the writer started a new lineage (reset or
  # promotion) and this node needs a fresh restore. Behind what the mirror held a minute ago means
  # the follower is stuck. Ours first, then the mirror, which only grows meanwhile.
  replica=$(tr -d '\n' <"$volume/mc-hub.db-txid" 2>/dev/null)
  if [ "$role" = replica ]; then
    primary=$(newest mc-hub-api)
    before=$(cat "$state/primary-txid" 2>/dev/null)
    if [ -n "$primary" ]; then
      echo "$primary" >"$state/primary-txid"
      [ -n "$replica" ] && lag=$((16#$primary - 16#$replica))
      if [ -z "$replica" ]; then
        report "litestream follower" fail "no local copy yet (its restore has not finished); $writer is at $(tx "$primary")"
      elif [[ $replica > $primary ]]; then
        report "litestream follower" fail "ours is at $(tx "$replica"), past $writer's newest $(tx "$primary"): $writer started a new history, so ours needs a fresh restore"
      elif [ -n "$before" ] && [[ $replica < $before ]]; then
        report "litestream follower" fail "ours is stuck at $(tx "$replica"), behind where $writer was a minute ago ($(tx "$before"))"
      else
        report "litestream follower" ok "ours is at $(tx "$replica"), $writer at $(tx "$primary")"
        date +%s >"$state/synced"
      fi
    else
      # The follower reads only that mirror: this copy no longer gets the primary's writes.
      report "litestream follower" fail "the relay's mirror of $writer's copy is missing or over 2 min old: it has not reached $writer over SFTP (docker logs litestream-relay); ours is at $(tx "$replica")"
    fi
  fi
fi

# --- 4. AppSec
# Probed the way Traefik's bouncer calls it, with Traefik's own key, so it goes red exactly when
# Traefik's queries are refused.
appsec_key=/opt/platform/edge/secrets/crowdsec-bouncer-key
appsec=000
if [ -s "$appsec_key" ]; then
  # The key goes through curl's config on stdin, never on a command line. A benign GET: AppSec answers allow.
  appsec=$(printf 'header = "X-Crowdsec-Appsec-Api-Key: %s"\n' "$(cat "$appsec_key")" |
    curl -s -o /dev/null -w '%{http_code}' -m 5 -K - -X POST \
      -H 'X-Crowdsec-Appsec-Ip: 127.0.0.1' -H 'X-Crowdsec-Appsec-Uri: /healthz' -H 'X-Crowdsec-Appsec-Verb: GET' \
      -H 'X-Crowdsec-Appsec-Host: localhost' -H 'X-Crowdsec-Appsec-User-Agent: platform-peer' \
      http://172.31.254.1:7422/) || true
  [[ $appsec =~ ^[0-9]{3}$ ]] || appsec=000
fi
if [ ! -s "$appsec_key" ]; then
  report "crowdsec appsec" fail "no bouncer key at $appsec_key"
elif [ "$appsec" = 200 ]; then
  report "crowdsec appsec" ok "AppSec on 172.31.254.1:7422 accepts Traefik's key"
elif [ "$appsec" = 401 ]; then
  report "crowdsec appsec" fail "AppSec refused Traefik's bouncer key (HTTP 401): it could not check it with the LAPI"
elif [ "$appsec" = 000 ]; then
  # 5: CrowdSec restarts on a node while the LAPI moves with the PostgreSQL leader
  # (platform/crowdsec/lapi.sh), like the "crowdsec lapi" check below.
  report "crowdsec appsec" fail "AppSec does not answer on 172.31.254.1:7422" 5
else
  report "crowdsec appsec" fail "AppSec answered HTTP $appsec"
fi

# --- 5. PostgreSQL (platform/postgres), on its nodes. Patroni and etcd on this node's mesh
# address (127.0.45.<n> for n<n>, group_vars postgres_mesh).
mesh=127.0.45.${NODE#n}
if [ -s /etc/platform/postgres/patroni.yml ]; then
  if cluster=$(curl -fsS -m 5 "http://$mesh:8008/cluster") &&
    leader=$(jq -er '.members[] | select(.role == "leader") | .name' <<<"$cluster"); then
    report postgres ok "Patroni answers; the leader is $leader"
    if [ "$leader" = "$NODE" ]; then
      standby=$(jq -r '[.members[] | select(.role == "sync_standby" and .state == "streaming") | .name] | join(", ")' <<<"$cluster")
      if [ -n "$standby" ]; then
        report "postgres standby" ok "$standby confirms every write with $NODE"
      else
        report "postgres standby" fail "no synchronous standby streams from $NODE: $(jq -c '[.members[] | {name, role, state}]' <<<"$cluster")" 3
      fi
      # 90: a node that just became the leader dumps within the hour (backup.sh).
      dumped=$(cat /var/lib/platform-postgres-backups/ok 2>/dev/null)
      if [[ $dumped =~ ^[0-9]+$ ]] && (($(date +%s) - dumped < 26 * 3600)); then
        report "postgres backup" ok "the last complete run was at $(date -u -d "@$dumped" '+%F %H:%M') UTC"
      else
        report "postgres backup" fail "no complete run of backup.sh in 26 h" 90
      fi
    fi
    # 5: lapi.sh follows a new leader within seconds, but its restart may take a minute.
    lapi=$(cat "$state/lapi" 2>/dev/null)
    if [ "$lapi" = "$([ "$leader" = "$NODE" ] && echo here || echo agent)" ]; then
      report "crowdsec lapi" ok "the LAPI is on $leader"
    else
      report "crowdsec lapi" fail "the leader is $leader, but this node's LAPI state is ${lapi:-unset}" 5
    fi
  else
    report postgres fail "Patroni does not answer on $mesh:8008, or names no leader"
  fi
fi
if [ -d /var/lib/platform-etcd ]; then
  if curl -fsS -m 5 "http://$mesh:2379/health" | jq -e '.health == "true"' >/dev/null; then
    report etcd ok "etcd on $mesh:2379 is healthy"
  else
    report etcd fail "etcd on $mesh:2379 is not healthy"
  fi
fi

# Metrics for the monitoring agent's node-exporter (platform/monitor), written atomically. No lag
# sample when it could not be measured: a gap in the panel, never a false 0.
metrics=/var/lib/node-exporter/platform.prom
cat >"$metrics.tmp" <<EOF
# HELP platform_lease_renewed 1 when this run renewed the edge lease.
platform_lease_renewed $renewed
# HELP platform_lease_writer The writer the edge lease named, as this node last saw it.
platform_lease_writer{writer="$writer"} 1
# HELP platform_role_primary 1 when this node's mc-hub-api database is the primary.
platform_role_primary $([ "$role" = primary ] && echo 1 || echo 0)
# HELP platform_replica_lag_txids Transactions the replica is behind the primary (0 on the primary).
${lag:+platform_replica_lag_txids $lag}
# HELP platform_appsec_ok 1 when this node's AppSec accepted Traefik's bouncer key in this run.
platform_appsec_ok $([ "$appsec" = 200 ] && echo 1 || echo 0)
EOF
mv -f "$metrics.tmp" "$metrics"
exit 0
