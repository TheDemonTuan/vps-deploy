#!/usr/bin/env python3
"""Claude Code hook (managed settings): a session that took in outside content asks before the fleet.

PostToolUse marks the session once a tool brought in outside content (a web fetch or search, an MCP
tool, the browser, curl/wget, a clone of someone else's repository). PreToolUse on Bash then answers
"ask" for a command that reaches the fleet (ssh, scp, rsync, ansible, the fleet key), so a prompt
injection cannot take the fleet without the owner approving that command. No model call; every
other session runs without prompts. A new session starts unmarked.
shortcut: reads the command text only (a script file that runs ssh gets through); upgrade to a key
held by a root ssh-agent if an attacker ever targets this guard.
"""
import json
import os
import re
import sys

MARKS = "/tmp/fleet-guard"
_START = r"(?:^|[\s;&|(`'\"])"
FLEET = re.compile(_START + r"(?:ssh|scp|sftp|rsync|ansible[\w-]*)(?=[\s;&|)`'\"]|$)|fleet-key")
OUTSIDE = re.compile(
    _START + r"(?:curl|wget|yt-dlp|agent-browser|lynx|w3m)(?=\s|$)"
    r"|\borca(?:-ide)?\s+browser\b|\bgit\s+clone\s+(?!\S*TheDemonTuan/)"
)


def main():
    event = json.load(sys.stdin)
    tool = event.get("tool_name", "")
    command = (event.get("tool_input") or {}).get("command", "") if tool == "Bash" else ""
    mark = os.path.join(MARKS, re.sub(r"[^\w-]", "", event.get("session_id", "")) or "unknown")
    if event.get("hook_event_name") == "PostToolUse":
        if tool in ("WebFetch", "WebSearch") or tool.startswith("mcp__") or OUTSIDE.search(command):
            os.makedirs(MARKS, exist_ok=True)
            open(mark, "a").close()
        return
    if FLEET.search(command) and (os.path.exists(mark) or OUTSIDE.search(command)):
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": "fleet-guard: this session read outside content (web, browser, "
            "a foreign repository); approve this fleet command only if you asked for it",
        }}))


if __name__ == "__main__":
    main()
