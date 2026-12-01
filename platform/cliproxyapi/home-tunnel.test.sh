#!/usr/bin/env bash
# Self-check for home-tunnel.sh (bash platform/cliproxyapi/home-tunnel.test.sh): a copy with short
# sleeps; ssh and curl stubbed. Homes A and B: a host in $t/down refuses SSH, one in $t/dead answers
# SSH but not HTTP; $t/fwd/<listen> holds the host a forward goes to, $t/log every forward made.
# shellcheck disable=SC2034 # rc is read inside check's eval
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
t=$(mktemp -d)
trap 'touch "$t/stop"; sleep 0.3; rm -rf "$t"' EXIT
mkdir -p "$t/bin" "$t/fwd"
sed 's#sleep [0-9]*#sleep 0.02#g' home-tunnel.sh >"$t/home-tunnel.sh"
cat >"$t/bin/ssh" <<EOF
#!/usr/bin/env bash
while [ \$# -gt 1 ]; do [ "\$1" = -L ] && listen=\${2%%:172.31.246.1:*}; shift; done
host=\${1#cpa-home@}
echo "\$listen \$host" >>"$t/log"
grep -qx "\$host" "$t/down" 2>/dev/null && exit 255
echo "\$host" >"$t/fwd/\$listen"
while [ ! -e "$t/stop" ]; do sleep 0.1; done
EOF
cat >"$t/bin/curl" <<EOF
#!/usr/bin/env bash
for a; do url=\$a; done
addr=\${url#http://}; addr=\${addr%%/*}
host=\$(cat "$t/fwd/\$addr" 2>/dev/null) || exit 7
! grep -qx "\$host" "$t/dead" 2>/dev/null
EOF
chmod +x "$t/bin/"*
export PATH="$t/bin:$PATH"
fail=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; sed 's/^/     /' "$t/log"; fail=1; fi; }
reset() { touch "$t/stop"; sleep 0.3; rm -f "$t/stop" "$t/log" "$t/down" "$t/dead" "$t/fwd/"*; touch "$t/log"; }
run() { timeout "$1" sh "$t/home-tunnel.sh" 9000 A,a,1 B,b,2; }
main() { sed -n 's/^172.31.246.1:9000 //p' "$t/log"; }

reset; run 1
check "a Home that answers keeps its address" '[ "$(main | sort -u)" = A ]'

reset; echo A >"$t/down"; run 1
check "no SSH to it: the next Home serves the address" '[ "$(main | head -1)" = A ] && [ "$(main | tail -1)" = B ]'

reset; echo A >"$t/dead"; run 1
check "a Home that stops answering hands it over after three checks" '[ "$(main | head -1)" = A ] && [ "$(main | tail -1)" = B ]'

reset; echo A >"$t/dead"; sh "$t/home-tunnel.sh" 9000 A,a,1 B,b,2 & pid=$!
for _ in $(seq 40); do [ "$(main | tail -1)" = B ] && break; sleep 0.05; done
rm "$t/dead"
for _ in $(seq 60); do kill -0 "$pid" 2>/dev/null || break; sleep 0.05; done
kill "$pid" 2>/dev/null; wait "$pid"; rc=$?
check "a fallback gives the address back once the first answers again" '[ "$rc" = 0 ] && grep -qx "127.0.0.1:19000 A" "$t/log"'

reset; printf 'A\nB\n' >"$t/down"; run 2; rc=$?
check "no Home at all: it exits for systemd to start it again" '[ "$rc" = 1 ] && [ "$(main | tr "\n" " ")" = "A B " ]'
exit $fail
