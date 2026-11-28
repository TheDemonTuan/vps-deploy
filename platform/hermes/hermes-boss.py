#!/usr/bin/python3
"""hermes-boss: ForceCommand of the SSH user hermes-boss (60-hermes-boss.conf, ansible/roles/hermes) on
a node whose Hermes agents the boss agent manages (group_vars hermes_boss_host). Its key can do this
and nothing else, and only to the agents listed in /etc/platform/hermes-boss.agents:

  list                       every agent: state, start, restarts, OOM kill
  <agent> status             the same for one agent
  <agent> logs [lines]       the container's last lines (default 200, at most 5000)
  <agent> restart            docker restart (cuts off its running chats)
  <agent> exec <command>     sh -c <command> in the agent's container as its user (hermes), in
                             /opt/data; stdin passes through (files: cat or tar over stdin/stdout)

Every call goes to the journal (identifier hermes-boss): the fleet logs keep the audit trail.
"""
import os
import sys
import syslog

AGENTS_FILE = "/etc/platform/hermes-boss.agents"
STATE = "{{.Name}} {{.State.Status}} since={{.State.StartedAt}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}"
USAGE = __doc__.split("\n\n")[1]


def fail(message: str) -> None:
    print(f"{message}\n\n{USAGE}", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    with open(AGENTS_FILE, encoding="utf-8") as f:
        agents = [line.strip() for line in f if line.strip() and not line.startswith("#")]
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "").strip()
    syslog.openlog("hermes-boss")
    syslog.syslog(f"from={os.environ.get('SSH_CLIENT', '?').split(' ')[0]} {command[:4000]}")
    head, _, rest = command.partition(" ")
    if head == "list" and not rest:
        os.execvp("docker", ["docker", "inspect", "-f", STATE, *agents])
    if head not in agents:
        fail(f"unknown agent {head!r}; agents here: {' '.join(agents)}")
    verb, _, arg = rest.strip().partition(" ")
    if verb == "status" and not arg:
        os.execvp("docker", ["docker", "inspect", "-f", STATE, head])
    if verb == "restart" and not arg:
        os.execvp("docker", ["docker", "restart", head])
    if verb == "logs":
        if arg and not arg.isdigit():
            fail("logs takes a line count")
        lines = min(max(int(arg or 200), 1), 5000)
        os.execvp("docker", ["docker", "logs", "--timestamps", "--tail", str(lines), head])
    if verb == "exec" and arg.strip():
        os.execvp("docker", ["docker", "exec", "-i", "-u", "hermes", "-w", "/opt/data", head, "sh", "-c", arg])
    fail(f"unknown request {rest!r}")


if __name__ == "__main__":
    main()
