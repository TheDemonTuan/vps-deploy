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
if diff -rq "$stage" "$dest" >/dev/null 2>&1; then exit 0; fi
rm -rf "$dest.old"
if [[ -e $dest ]]; then mv "$dest" "$dest.old"; fi
mv "$stage" "$dest"
rm -rf "$dest.old"
echo changed
