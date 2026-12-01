#!/usr/bin/env bash
# bouncer-plugin.sh TARBALL PATCH DEST (roles/edge): DEST becomes TARBALL's tree (a GitHub archive, one
# top directory) with PATCH applied; prints "changed" only when DEST changed (Traefik then restarts).
# A patch that no longer applies fails here and leaves DEST as it was.
set -euo pipefail
[[ $# == 3 ]] || { echo 'Usage: bouncer-plugin.sh TARBALL PATCH DEST' >&2; exit 2; }
tarball=$1 patch=$2 dest=$3
mkdir -p "$(dirname "$dest")"
stage=$(mktemp -d "$dest.XXXXXX")
trap 'rm -rf "$stage"' EXIT
chmod 755 "$stage"
tar -xzf "$tarball" -C "$stage" --strip-components=1 --no-same-owner
# Inside a git work tree, git apply would skip a git-format patch's paths without failing.
GIT_CEILING_DIRECTORIES=$(dirname "$stage") git -C "$stage" apply -p1 <"$patch"
if [[ -e $dest ]]; then
  # Only exit 1 means "differs": 2 (no diff, an unreadable file) would replace and restart every run.
  rc=0
  diff -rq "$stage" "$dest" >/dev/null || rc=$?
  [[ $rc != 0 ]] || exit 0
  [[ $rc == 1 ]] || { echo "bouncer-plugin.sh: diff failed (exit $rc); $dest left as it was" >&2; exit 1; }
fi
rm -rf "$dest.old"
if [[ -e $dest ]]; then mv "$dest" "$dest.old"; fi
mv "$stage" "$dest"
rm -rf "$dest.old"
echo changed
