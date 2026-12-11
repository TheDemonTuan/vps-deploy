#!/usr/bin/env bash
# backup.sh (codeshare-db-backup.timer, hourly): one dump of CodeShare's database (pg_dump -Fc) per
# UTC day in /var/lib/codeshare-db-backups (14 days kept) and in OCI Object Storage
# (/etc/platform/oci-backup-url, peer.sh's write-only pre-authenticated URL; versioned, never read
# back from here). A day's dump is made once; its upload is retried every hour until it succeeds.
# `ok` holds the time of the last complete run. Restore: platform/README.md "CodeShare".
set -euo pipefail
dir=/var/lib/codeshare-db-backups
f=$dir/codeshare-$(date -u +%F).dump
if [ ! -s "$f" ]; then
  docker exec codeshare-db pg_dump -U codeshare -Fc codeshare >"$f.tmp"
  mv -f "$f.tmp" "$f"
fi
if [ ! -e "$f.uploaded" ]; then
  # The URL stays off the command line.
  printf 'url = "%s%s"\n' "$(cat /etc/platform/oci-backup-url)" "${f##*/}" |
    curl -fsS -m 600 -o /dev/null -K - -T "$f"
  touch "$f.uploaded"
fi
find "$dir" -maxdepth 1 -name '*.dump*' -mtime +14 -delete
date +%s >"$dir/ok"
