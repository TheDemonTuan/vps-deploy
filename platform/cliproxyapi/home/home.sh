#!/usr/bin/env bash
# home.sh: CLIProxyAPI Home's database copy on the other CLIProxyAPI nodes, and moving Home to one of
# them by hand (platform/README.md "CLIProxyAPI", Home failover).
#   home.sh guard              cliproxyapi-home-guard.service (at boot, before Docker) and its timer
#                              (every minute). On the node holding Home: publish its epoch, and step
#                              aside once another node publishes a newer one, so an old Home back
#                              from an outage never refreshes the accounts' tokens beside the new one.
#   home.sh promote [--force]  on a follower: its copy (about a second old) becomes this node's Home.
# Home's node replicates home.db with Litestream (litestream.yml, profile primary) into
# /srv/platform-sync/litestream/cliproxyapi-home; every other CLIProxyAPI node mirrors that over
# read-only SFTP (relay, platform/sync/relay.sh) and follows it into /var/lib/cliproxyapi-home-follow
# (profile replica). The epoch: /etc/platform/cliproxyapi/home-epoch on the node holding Home (1 for
# the first Home, a promotion's unix time after), published read-only as /cliproxyapi-home.epoch.
set -euo pipefail
umask 077
[ -n "${NODE:-}" ] || . /etc/platform/peer.env
dir=/opt/platform/cliproxyapi-home
data=/var/lib/cliproxyapi-home
follow=/var/lib/cliproxyapi-home-follow
relay=/var/lib/platform-relay/cliproxyapi-home
served=/srv/platform-sync/litestream/cliproxyapi-home
epoch=/etc/platform/cliproxyapi/home-epoch
published=/srv/platform-sync/cliproxyapi-home.epoch

home() { docker compose -f "$dir/compose.yml" "$@"; }
copy() { docker compose -f "$dir/litestream.yml" "$@"; }

# The newest epoch another node publishes; 0 when none does (or none answers).
others() {
  local best=0 id ip rest tmp
  tmp=$(mktemp -d)
  while read -r id ip rest; do
    [[ $id =~ ^n[0-9]+$ ]] && [ "$id" != "$NODE" ] || continue
    printf 'get /cliproxyapi-home.epoch %s\n' "$tmp/$id" |
      sftp -q -b - -i /etc/platform/sync_key -o BatchMode=yes -o ConnectTimeout=5 \
        -o ServerAliveInterval=3 -o ServerAliveCountMax=2 -o StrictHostKeyChecking=yes \
        -o UserKnownHostsFile=/etc/platform/known_hosts "platform-sync@$ip" >/dev/null 2>&1 || true
    local got
    got=$(cat "$tmp/$id" 2>/dev/null || true)
    if [[ $got =~ ^[0-9]+$ ]] && (( got > best )); then best=$got; fi
  done </etc/platform/nodes
  rm -rf "$tmp"
  echo "$best"
}

publish() {
  cmp -s "$epoch" "$published" && return
  cp "$epoch" "$published.tmp" && chmod 0644 "$published.tmp" && mv -f "$published.tmp" "$published"
}

# Out of the way, kept: Home and its Litestream stopped, its directory moved (at boot this runs
# before Docker: the old container restarts without the accounts), the epoch withdrawn.
fence() {
  if systemctl is-active --quiet docker; then
    home down || true
    copy --profile primary down || true
  fi
  [ ! -d "$data" ] || mv "$data" "$data.fenced-$(date -u +%Y%m%dT%H%M%SZ)"
  rm -rf "$served" "$published" "$epoch"
}

case ${1:-} in
  guard)
    [ -s "$epoch" ] || exit 0  # Home does not run here
    mine=$(cat "$epoch")
    newer=$(others)
    if (( newer > mine )); then
      echo "Home: another node holds a newer Home (epoch $newer, this one $mine); stepping aside" >&2
      fence
    else
      publish
    fi ;;
  promote)
    [ ! -s "$epoch" ] || { echo 'Home already runs here' >&2; exit 1; }
    [ -s "$follow/home.db" ] && [[ $(cat "$follow/home.db-txid" 2>/dev/null) =~ ^[0-9a-f]{16}$ ]] ||
      { echo "no copy of Home's database in $follow" >&2; exit 1; }
    # Two Homes would refresh the same single-use refresh tokens: the losing copy's accounts die.
    if [ "${2:-}" != --force ] && curl -fsS -m 5 -o /dev/null http://172.31.246.1:8327/management.html; then
      echo 'Home still answers through the tunnel: stop it on its node first, or --force (it then steps aside within a minute, once it reaches this node)' >&2
      exit 1
    fi
    now=$(date +%s)
    newest=$(others)
    (( now > newest )) || { echo "clock behind the newest epoch ($newest)" >&2; exit 1; }
    systemctl disable --now cliproxyapi-home-tunnel.service 2>/dev/null || true
    copy --profile replica down
    install -d -o 10011 -g 10011 -m 0750 "$data"  # 0750: see the cliproxyapi role (its copy's ACL)
    if [ -n "$(find "$data" -maxdepth 1 -name 'home.db*' -print -quit)" ]; then
      aside=$(mktemp -d "$data/fenced-$(date -u +%Y%m%dT%H%M%SZ)-XXXX")
      find "$data" -maxdepth 1 -name 'home.db*' -exec mv -t "$aside" {} +
    fi
    # The follower's file with its WAL, checked; the copy keeps its place until Home answers.
    python3 - "$follow/home.db" "$data/.promote.tmp" <<'PY'
import sqlite3, sys
with sqlite3.connect('file:' + sys.argv[1] + '?mode=ro', uri=True) as src, sqlite3.connect(sys.argv[2]) as dst:
    src.backup(dst)
    if dst.execute('pragma quick_check').fetchall() != [('ok',)] or not dst.execute('select 1 from auth limit 1').fetchone():
        raise SystemExit('invalid copy of Home\'s database (or no accounts)')
PY
    chown 10011:10011 "$data/.promote.tmp"
    mv -f "$data/.promote.tmp" "$data/home.db"
    # A new lineage: the old node's copy and this file's earlier Litestream state end here.
    rm -rf "$served" "$data/.home.db-litestream"
    install -d -o 10011 -g 10011 -m 0750 "$served"
    echo "$now" >"$epoch.tmp" && mv -f "$epoch.tmp" "$epoch"
    publish
    home up -d --wait --wait-timeout 120
    copy --profile primary up -d
    find "$follow" "$relay" -mindepth 1 -delete
    echo "Home runs here (epoch $now). Set cliproxyapi_home to this node in ansible/group_vars/edge.yml, then the cliproxyapi tag on every node." ;;
  *) echo "usage: $0 guard | promote [--force]" >&2; exit 2 ;;
esac
