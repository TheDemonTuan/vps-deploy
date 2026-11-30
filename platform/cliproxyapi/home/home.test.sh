#!/usr/bin/env bash
# Self-check for home.sh (bash platform/cliproxyapi/home/home.test.sh): a copy with its paths moved
# into a temporary directory; docker, systemctl, curl and sftp stubbed (the other nodes' published
# epochs are $t/remote/<ip>/cliproxyapi-home.epoch; Home answers through the tunnel while $t/answers exists).
# shellcheck disable=SC2034 # rc is read inside check's eval
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
mkdir -p "$t/bin" "$t/etc/cliproxyapi" "$t/srv" "$t/opt" "$t/var/cliproxyapi-home-follow" "$t/var/platform-relay/cliproxyapi-home/copy"
sed -e "s#/etc/platform#$t/etc#g; s#/var/lib#$t/var#g; s#/srv/platform-sync#$t/srv#g; s#/opt/platform#$t/opt#g;
  s#chown 10011:10011#chown $(id -u):$(id -g)#; s#-o 10011 -g 10011#-o $(id -u) -g $(id -g)#g" home.sh >"$t/home.sh"
printf 'NODE=n2\n' >"$t/etc/peer.env"
printf '# id ip host key\nn1 10.0.0.1 ecdsa-sha2-nistp256 AAAAone\nn2 10.0.0.2 ecdsa-sha2-nistp256 AAAAtwo\nn3 10.0.0.3 ecdsa-sha2-nistp256 AAAAthree\n' >"$t/etc/nodes"
cat >"$t/bin/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >>"$t/log"
EOF
cat >"$t/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "systemctl \$*" >>"$t/log"
EOF
cat >"$t/bin/curl" <<EOF
#!/usr/bin/env bash
[ -e "$t/answers" ]
EOF
cat >"$t/bin/sftp" <<EOF
#!/usr/bin/env bash
read -r op src dest
last=\${!#}; ip=\${last#*@}
[ "\$op" = get ] && cp "$t/remote/\$ip\$src" "\$dest"
EOF
chmod +x "$t/bin/"*
fail=0
run() { : >"$t/log"; PATH="$t/bin:$PATH" bash "$t/home.sh" "$@" >"$t/output" 2>&1; echo $?; }
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; sed 's/^/     /' "$t/output" "$t/log"; fail=1; fi; }
publishes() { mkdir -p "$t/remote/$1"; echo "$2" >"$t/remote/$1/cliproxyapi-home.epoch"; }
# A follower's copy: a SQLite database with the given number of accounts, and its Litestream position.
copy() {
  rm -f "$t/var/cliproxyapi-home-follow/home.db"
  python3 -c "import sqlite3, sys; db = sqlite3.connect(sys.argv[1]); db.execute('create table auth (id text)')
db.executemany('insert into auth values (?)', [('a',)] * int(sys.argv[2])); db.commit()" "$t/var/cliproxyapi-home-follow/home.db" "$1"
  echo 0000000000000010 >"$t/var/cliproxyapi-home-follow/home.db-txid"
}

rc=$(run guard)
check "guard does nothing where Home does not run" '[ "$rc" = 0 ] && [ ! -s "$t/log" ] && [ ! -e "$t/srv/cliproxyapi-home.epoch" ]'

rc=$(run promote)
check "promote refuses without a copy" '[ "$rc" = 1 ] && [ ! -e "$t/etc/cliproxyapi/home-epoch" ] && [ ! -s "$t/log" ]'

copy 3; touch "$t/answers"; rc=$(run promote)
check "promote refuses while the old Home still answers" '[ "$rc" = 1 ] && [ ! -e "$t/etc/cliproxyapi/home-epoch" ] && [ ! -s "$t/log" ]'

rm "$t/answers"; copy 0; rc=$(run promote)
check "a copy without accounts is refused and Home does not start" '[ "$rc" != 0 ] && [ ! -e "$t/etc/cliproxyapi/home-epoch" ] &&
  [ ! -e "$t/var/cliproxyapi-home/home.db" ] && ! grep -q "compose.yml up" "$t/log"'

copy 3; publishes 10.0.0.1 1; touch "$t/var/platform-relay/cliproxyapi-home/copy/x"; rc=$(run promote)
check "promote makes the copy this node's Home, with a newer epoch" '[ "$rc" = 0 ] &&
  [ "$(python3 -c "import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute(\"select count(*) from auth\").fetchone()[0])" "$t/var/cliproxyapi-home/home.db")" = 3 ] &&
  (( $(cat "$t/etc/cliproxyapi/home-epoch") > 1 )) && cmp -s "$t/etc/cliproxyapi/home-epoch" "$t/srv/cliproxyapi-home.epoch" &&
  [ "$(stat -c %a "$t/srv/cliproxyapi-home.epoch")" = 644 ] && [ -d "$t/srv/litestream/cliproxyapi-home" ]'
check "and starts Home and its Litestream there, without the tunnel and the follower" 'grep -q "systemctl disable --now cliproxyapi-home-tunnel.service" "$t/log" &&
  grep -q "litestream.yml --profile replica down" "$t/log" && grep -q "compose.yml up -d --wait" "$t/log" && grep -q "litestream.yml --profile primary up -d" "$t/log" &&
  [ -z "$(find "$t/var/cliproxyapi-home-follow" "$t/var/platform-relay/cliproxyapi-home" -mindepth 1)" ]'

rc=$(run promote)
check "promote refuses where Home already runs" '[ "$rc" = 1 ] && [ ! -s "$t/log" ]'

publishes 10.0.0.3 5; rc=$(run guard)
check "guard keeps a Home newer than the others' and keeps publishing it" '[ "$rc" = 0 ] && [ -s "$t/etc/cliproxyapi/home-epoch" ] && [ -e "$t/var/cliproxyapi-home/home.db" ]'

publishes 10.0.0.3 "$(( $(cat "$t/etc/cliproxyapi/home-epoch") + 1 ))"; rc=$(run guard)
check "guard steps aside for a newer Home elsewhere, keeping its data" '[ "$rc" = 0 ] && [ ! -e "$t/etc/cliproxyapi/home-epoch" ] &&
  [ ! -e "$t/srv/cliproxyapi-home.epoch" ] && [ ! -e "$t/srv/litestream/cliproxyapi-home" ] && [ ! -e "$t/var/cliproxyapi-home" ] &&
  ls "$t"/var/cliproxyapi-home.fenced-*/home.db >/dev/null 2>&1 && grep -q "compose.yml down" "$t/log" && grep -q "litestream.yml --profile primary down" "$t/log"'

exit $fail
