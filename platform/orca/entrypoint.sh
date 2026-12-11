#!/bin/sh
# Orca workspace entrypoint (platform/orca/Dockerfile): the owner's Claude Code and statusline
# settings into a new home once (seed/), then the command. Later edits in the home stay; the proxy,
# models and permissions are pinned in /etc/claude-code/managed-settings.json instead.
set -eu
seed() {
	[ -e "$HOME/$1" ] && return 0
	mkdir -p "$(dirname "$HOME/$1")"
	cp "/opt/orca-seed/$2" "$HOME/$1"
}
seed .claude/settings.json claude-settings.json
seed .claude.json claude.json
seed .config/ccstatusline/settings.json ccstatusline.json
mkdir -p "$HOME/work"
exec "$@"
