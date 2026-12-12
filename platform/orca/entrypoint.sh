#!/bin/sh
# Orca entrypoint (platform/orca/Dockerfile): the owner's Claude Code and statusline settings into a
# new home once (seed/), the screen, then the command. Later edits in the home stay; the proxy,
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
# Claude Code updates itself (managed-settings.json allows it): its native install in the home,
# ~/.local/bin/claude, first on PATH. A new home gets it from the image's copy, in the background.
[ -x "$HOME/.local/bin/claude" ] || { /usr/local/bin/claude install latest >/dev/null 2>&1 & }

# The screen (DISPLAY :1): an X server whose VNC listens on loopback only, Openbox, noVNC on :6080
# for Traefik (https://<name>-screen.thedemontuan.dev, behind Access) and the agents' browser on it:
# Chrome with its profile (the owner's sign-ins) in the home and DevTools on loopback :9222, which
# agent-browser attaches to (AGENT_BROWSER_CDP, the "browser" skill). Each is restarted if it dies.
keep() { while :; do "$@" >/dev/null 2>&1 || true; sleep 2; done; }
# A restarted container keeps /tmp, and Xvnc refuses a display whose lock is left there; Chrome
# likewise refuses a profile whose lock names this hostname and a pid that may now be another's.
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 "$HOME"/.browser/Singleton*
keep Xvnc :1 -geometry 1600x900 -depth 24 -SecurityTypes None -localhost -rfbport 5901 -AlwaysShared &
keep env DISPLAY=:1 openbox &
keep websockify --web /usr/share/novnc 6080 127.0.0.1:5901 &
# A stopped container kills Chrome: no "Restore pages?" bubble over the page afterwards.
keep env DISPLAY=:1 google-chrome --user-data-dir="$HOME/.browser" --remote-debugging-port=9222 \
	--password-store=basic --no-first-run --no-default-browser-check --start-maximized --hide-crash-restore-bubble &
exec "$@"
