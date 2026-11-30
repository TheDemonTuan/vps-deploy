#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
helper="$root/lib/traefik.sh"
for bad in '/a/../healthz X-Demo-Route-Generation' '/healthz Bad:Header' '/healthz X-Demo-Route-Generation?'; do
  read -r path header <<< "$bad"
  if bash "$helper" probe demo.fixture.test "$path" "$header" >/dev/null 2>&1; then echo UNSAFE_PROBE_ACCEPTED >&2; exit 1; fi
done
if bash "$helper" cutover api.test.invalid /tmp/path /tmp/old /tmp/new "$(printf 'a%.0s' {1..64})" "$(printf 'b%.0s' {1..64})" blue "$(printf 'c%.0s' {1..32})" green "$(printf 'd%.0s' {1..32})" /tmp/publisher '/healthz?query' X-Demo-Route-Generation 30 >/dev/null 2>&1; then echo UNSAFE_CUTOVER_ACCEPTED >&2; exit 1; fi
