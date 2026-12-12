#!/usr/bin/env bash
# backup.sh (postgres-backup.timer, hourly, on the database nodes): on the PostgreSQL leader only,
# one dump of each database (pg_dump -Fc) per UTC day in /var/lib/platform-postgres-backups (14
# days kept) and in OCI Object Storage (/etc/platform/oci-backup-url, peer.sh's write-only
# pre-authenticated URL; versioned, never read back from here). A day's dump is made once; its
# upload is retried hourly that day. `ok` dates the oldest dump of the last fully uploaded set:
# peer.sh alerts when the leader's is over a day old. Restore: platform/README.md "PostgreSQL".
set -euo pipefail
. /etc/platform/peer.env
dir=/var/lib/platform-postgres-backups
curl -fsS -m 5 -o /dev/null "http://127.0.45.${NODE#n}:8008/primary" || exit 0
day=$(date -u +%F)
dbs=$(docker exec postgres psql -AtXc "select datname from pg_database where not datistemplate and datname <> 'postgres' order by 1")
[ -n "$dbs" ] || exit 1
oldest=$(date +%s)
for db in $dbs; do
  f=$dir/$db-$day.dump
  if [ ! -s "$f" ]; then
    docker exec postgres pg_dump -Fc "$db" >"$f.tmp"
    test -s "$f.tmp"
    rm -f "$f.uploaded"
    mv -f "$f.tmp" "$f"
  fi
  stamp=$(stat -c %Y "$f")
  if ((stamp < oldest)); then oldest=$stamp; fi
done
# An outage at OCI must not prevent the other databases from being backed up locally.
for db in $dbs; do
  f=$dir/$db-$day.dump
  [ ! -e "$f.uploaded" ] || continue
  # The URL stays off the command line.
  printf 'url = "%spostgres-%s"\n' "$(cat /etc/platform/oci-backup-url)" "${f##*/}" |
    curl -fsS -m 600 -o /dev/null -K - -T "$f"
  touch "$f.uploaded"
done
find "$dir" -maxdepth 1 -name '*.dump*' -mtime +14 -delete
printf '%s\n' "$oldest" >"$dir/ok.tmp"
mv -f "$dir/ok.tmp" "$dir/ok"
