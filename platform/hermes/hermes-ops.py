#!/usr/bin/python3
"""hermes-ops: ForceCommand of the SSH user hermes-ops (61-hermes-ops.conf, ansible/roles/ops), run as
root through sudo: the boss agent's `ops` (ops.sh) on this node. Read-only checks at any time; root
for an hour, to the chat session that sent the owner's 6-digit code only (TOTP, RFC 6238: SHA-1,
30 seconds, the base32 secret in /etc/platform/hermes-ops.totp, also in the owner's authenticator app).
The session is ops.sh's HERMES_OPS_SESSION (Hermes' HERMES_SESSION_ID; ssh SendEnv, sshd AcceptEnv,
sudo env_keep): another chat, a cron job or a subagent gets no root from someone else's code.

  status                     uptime, memory, disk, failed units, containers, root lock
  containers | stats | top | ports | firewall
  logs <container> [lines]   the container's last lines (default 200, at most 5000)
  inspect <container>        docker inspect without its environment
  journal [unit] [lines]     the journal, or one unit's (default 200 lines, at most 5000)
  unit <unit>                systemctl status
  quota [refresh] [provider] CLIProxyAPI's accounts and what is left of their quota windows, from
                             Home's last probe; `refresh` asks every account (of the provider)
                             upstream first, about a minute and a half for all
  unlock <code>              root for an hour, for the calling session only; a code works for 10
                             minutes, once; after 3 wrong codes in 15 minutes no code is checked
                             for 15 minutes
  lock                       root off again
  root <command>             bash -c <command> as root while unlocked for this session; stdin passes
  github <method> </path> [json]
                             the GitHub API as the owner while unlocked for this session (his token
                             in /etc/platform/hermes-ops.github, on the boss's node only); prints
                             HTTP <status>, then the body
  cloudflare <method> </path> [json]
                             the same for the Cloudflare API (/client/v4; his token in
                             /etc/platform/hermes-ops.cloudflare, usable from the boss's node only).
                             A token Cloudflare creates or rolls is never printed: it stays here
                             (/run) and the next request's {{new_token}} becomes it
  <anything else>            the same as root (ansible, scp and rsync send their own commands)

Every call goes to the journal (identifier hermes-ops, with the caller's address); an unlock and a
wrong code also go to the fleet's alert chat. The unlock lives in /run: a reboot locks.
"""
import base64
import calendar
import fcntl
import hashlib
import hmac
import json
import os
import re
import struct
import subprocess
import sys
import syslog
import time
import urllib.parse
import urllib.request

SECRET = "/etc/platform/hermes-ops.totp"
GITHUB = "/etc/platform/hermes-ops.github"
CLOUDFLARE = "/etc/platform/hermes-ops.cloudflare"
# A token Cloudflare returns on create (POST …/tokens) or roll (PUT …/tokens/<id>/value).
NEW_TOKEN = re.compile(r"/(user|accounts/[0-9a-f]{32})/tokens(/[0-9a-f]{32}/value)?/?$")
STATE = "/run/hermes-ops"
UNLOCK_SECONDS = 3600
FAILS_ALLOWED, FAILS_WINDOW = 3, 900
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._:-]*")
# CLIProxyAPI Home's management API: on Home's node, or the forward to it on the others; its key
# stays here (/etc/platform/cliproxyapi/.env), the caller sees only the quota table.
HOME_API = "http://172.31.246.1:8327/v8/management/"
HOME_ENV = "/etc/platform/cliproxyapi/.env"
USAGE = __doc__.split("\n\n")[1]
READ = {
    "containers": ["docker", "ps", "-a", "--format", "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"],
    "stats": ["docker", "stats", "--no-stream", "--format", "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}\t{{.BlockIO}}\t{{.PIDs}}"],
    "ports": ["ss", "-tulpn"],
    "firewall": ["nft", "-t", "list", "ruleset"],
}


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(2)


def clock(t: int) -> str:
    return time.strftime("%H:%M", time.gmtime(t + 7 * 3600)) + " Vietnam time"


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000)


def state(name: str) -> str:
    try:
        with open(os.path.join(STATE, name), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def save(name: str, value: str) -> None:
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    path = os.path.join(STATE, name)
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.write(value)
    os.replace(path + ".new", path)


def unlocked_until(now: int) -> int:
    until = int(state("until") or 0)
    return until if until > now else 0


def recent_fails(now: int) -> list:
    return [int(t) for t in state("fails").split() if now - int(t) < FAILS_WINDOW]


def lockout(now: int) -> int:
    """Until when no code is checked, after FAILS_ALLOWED wrong ones; else 0."""
    fails = recent_fails(now)
    return min(fails) + FAILS_WINDOW if len(fails) >= FAILS_ALLOWED else 0


def unlock(code: str, now: int, session: str) -> int:
    """Unlocks root for *session* and returns until when; 0 for a wrong or already used code (counted)."""
    with open(SECRET, encoding="utf-8") as f:
        secret = f.read().strip().replace(" ", "")
    last = int(state("step") or 0)
    step = now // 30
    # Codes up to 10 minutes old (the owner's message can wait behind a running turn), one step
    # ahead for clock drift; a step at or below the last one used is a replay.
    for s in range(step - 20, step + 2):
        if s > last and hmac.compare_digest(totp(secret, s), code):
            save("step", str(s))
            save("session", session)
            save("fails", "")
            save("until", str(now + UNLOCK_SECONDS))
            return now + UNLOCK_SECONDS
    save("fails", " ".join(str(t) for t in recent_fails(now) + [now]))
    return 0


def notify(text: str) -> None:
    """The fleet's alert chat (peer.env TELEGRAM_CHAT_ID, /etc/platform/telegram-token), as backup.sh."""
    try:
        with open("/etc/platform/peer.env", encoding="utf-8") as f:
            env = dict(line.split("=", 1) for line in f.read().splitlines() if "=" in line)
        with open("/etc/platform/telegram-token", encoding="utf-8") as f:
            token = f.read().strip()
        data = urllib.parse.urlencode({"chat_id": env["TELEGRAM_CHAT_ID"], "text": f"{env.get('NAME', '?')}: {text}"})
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data.encode(), timeout=10).read()
    except Exception as e:  # the unlock must not hang on Telegram; the journal has it
        syslog.syslog(f"telegram failed: {type(e).__name__}")


def count(arg: str, default: int = 200) -> str:
    if arg and not arg.isdigit():
        fail("the line count must be a number")
    return str(min(max(int(arg or default), 1), 5000))


def name(arg: str) -> str:
    if not NAME.fullmatch(arg):
        fail(f"not a container or unit name: {arg!r}")
    return arg


def home(method: str, path: str, body=None) -> dict:
    key = ""
    try:
        with open(HOME_ENV, encoding="utf-8") as f:
            for line in f:
                if line.startswith("MANAGEMENT_PASSWORD="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
    except FileNotFoundError:
        pass
    if not key:
        fail("no CLIProxyAPI on this node")
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(HOME_API + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        fail(f"CLIProxyAPI Home answered {e.code} to {method} {path.split('?')[0]}")
    except OSError as e:
        fail(f"CLIProxyAPI Home unreachable: {e}")


def api(service: str, args: str) -> None:
    """The GitHub or Cloudflare API as the owner: `<METHOD> </path> [JSON body]`, the body kept as sent
    (spaces too)."""
    method, _, rest = args.partition(" ")
    path, _, body = rest.strip().partition(" ")
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE") or not path.startswith("/"):
        fail(f"{service} GET|POST|PUT|PATCH|DELETE /<path> [JSON body]")
    if service == "github":
        secret, url = GITHUB, "https://api.github.com"
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    else:
        secret, url, headers = CLOUDFLARE, "https://api.cloudflare.com/client/v4", {}
        if "{{new_token}}" in body:
            if not state("new_token"):
                fail("no new token here: create or roll one with `cloudflare` first")
            body = body.replace("{{new_token}}", state("new_token"))
    try:
        with open(secret, encoding="utf-8") as f:
            token = f.read().strip()
    except FileNotFoundError:
        fail(f"no owner {service} token on this node: the boss's node has it")
    req = urllib.request.Request(
        url + path, data=None if method == "GET" else body.strip().encode(), method=method,
        headers={**headers, "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, text = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read()
    except OSError as e:
        fail(f"{service} unreachable: {e}")
    if service == "cloudflare" and status < 400 and NEW_TOKEN.search(path.split("?")[0]):
        found = json.loads(text)
        result = found.get("result")
        if isinstance(result, str):  # roll: the new value is the result
            save("new_token", result)
            found["result"] = "{{new_token}}"
        elif isinstance(result, dict) and result.get("value"):
            save("new_token", result["value"])
            result["value"] = "{{new_token}}"
        text = json.dumps(found).encode()
    print(f"HTTP {status}")
    print(text.decode("utf-8", "replace"))
    sys.exit(0 if status < 400 else 1)


def when(stamp) -> str:
    """Home's UTC stamp (2026-11-30T12:41:54.9Z) as Vietnam time."""
    if not stamp:
        return "-"
    t = calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))
    return time.strftime("%d/%m %H:%M", time.gmtime(t + 7 * 3600))


def quota(args: list) -> None:
    refresh = bool(args) and args[0] == "refresh"
    args = args[1:] if refresh else args
    if len(args) > 1:
        fail("quota [refresh] [provider]")
    query = "quota/credentials?limit=200&sort=risk_desc"  # 200: Home's largest page
    if args:
        query += "&provider=" + urllib.parse.quote(name(args[0]))
    if refresh:
        home("POST", "quota/collect", {"providers": args} if args else {})
        for _ in range(40):  # Home asks every account in turn; ~90 s for all
            time.sleep(5)
            if not home("GET", query.replace("limit=200", "limit=1")).get("summary", {}).get("collecting"):
                break
    found = home("GET", query)
    s = found.get("summary", {})
    print(f"{s.get('total_credentials', 0)} accounts: {s.get('healthy', 0)} healthy, {s.get('low', 0)} low, "
          f"{s.get('exhausted', 0)} exhausted, {s.get('unknown', 0)} unknown, {s.get('error', 0)} error; "
          f"{s.get('stale', 0)} stale, {s.get('never', 0)} never probed (Vietnam time)")
    for c in found.get("items", []):
        windows = []
        for w in c.get("primary_windows") or []:
            period = f"{w.get('period_value') or ''}{w.get('period_unit') or w.get('id', '?')}"
            if w.get("scope") == "model" and w.get("scope_id"):  # Antigravity: Gemini, and Claude/GPT ("third-party")
                period += f" {w['scope_id']}"
            rest = w.get("remaining")
            rest = round(rest) if isinstance(rest, (int, float)) else "?"
            left = "unlimited" if w.get("is_unlimited") else f"{rest}{'%' if w.get('unit') == 'percentage' else ''} left"
            windows.append(f"{period} {left} (resets {when(w.get('reset_at'))})")
        print(f"{c.get('provider', '?'):<12} {c.get('label') or c.get('account') or c.get('credential_id'):<36} "
              f"{c.get('credential_status', '?'):<11} {c.get('quota_status', '?'):<9} "
              f"{'; '.join(windows) or '-'}  [{c.get('freshness', '?')}, seen {when(c.get('observed_at'))}"
              f"{', ' + str(c['error'])[:120] if c.get('error') else ''}]")
    sys.exit(0)


def read(verb: str, args: list, now: int) -> None:
    if verb in READ and not args:
        os.execvp(READ[verb][0], READ[verb])
    if verb == "status" and not args:
        until = unlocked_until(now)
        print(f"root: {'unlocked until ' + clock(until) + ' for session ' + state('session') if until else 'locked'}", flush=True)
        for argv in (["uptime"], ["free", "-h"], ["df", "-h", "-x", "tmpfs", "-x", "devtmpfs", "-x", "overlay"],
                     ["systemctl", "--failed", "--no-pager"], READ["containers"]):
            subprocess.run(argv, check=False)
        sys.exit(0)
    if verb == "top" and not args:
        out = subprocess.run(["ps", "-eo", "pid,user,%cpu,%mem,rss,etime,comm", "--sort=-%cpu"],
                             capture_output=True, text=True, check=False).stdout
        print("\n".join(out.splitlines()[:41]))
        sys.exit(0)
    if verb == "logs" and 1 <= len(args) <= 2:
        os.execvp("docker", ["docker", "logs", "--timestamps", "--tail", count(args[1] if len(args) > 1 else ""), name(args[0])])
    if verb == "inspect" and len(args) == 1:
        out = subprocess.run(["docker", "inspect", name(args[0])], capture_output=True, text=True, check=False)
        if out.returncode:
            fail(out.stderr.strip())
        found = json.loads(out.stdout)
        for c in found:
            c.get("Config", {}).pop("Env", None)
        print(json.dumps(found, indent=1))
        sys.exit(0)
    if verb == "journal" and len(args) <= 2:
        lines = count(args.pop() if args and args[-1].isdigit() else "")
        unit = ["-u", name(args[0])] if args else []
        os.execvp("journalctl", ["journalctl", "--no-pager", "-n", lines, *unit])
    if verb == "unit" and len(args) == 1:
        os.execvp("systemctl", ["systemctl", "status", "--no-pager", "-l", "-n", "50", name(args[0])])
    if verb == "quota" and len(args) <= 2:
        quota(args)
    fail(f"unknown request {' '.join([verb, *args])!r}\n\n{USAGE}")


def main() -> None:
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "").strip()
    caller = os.environ.get("SSH_CLIENT", "?").split(" ")[0]
    session = os.environ.get("HERMES_OPS_SESSION", "").strip()
    session = session if NAME.fullmatch(session) else ""
    head, _, rest = command.partition(" ")
    rest = rest.strip()
    syslog.openlog("hermes-ops")
    syslog.syslog(f"from={caller} session={session or '-'} {'unlock <code>' if head == 'unlock' else command[:4000]}")
    now = int(time.time())
    if head == "unlock":
        if not (rest.isdigit() and len(rest) == 6):
            fail("unlock takes the owner's 6-digit code")
        if not session:
            fail("unlock needs the chat session doing the work: run `ops` from it (HERMES_SESSION_ID)")
        os.makedirs(STATE, mode=0o700, exist_ok=True)
        with open(os.path.join(STATE, "lock"), "w", encoding="utf-8") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)  # parallel sessions must not each get FAILS_ALLOWED tries
            held = lockout(now)
            if held:
                fail(f"refused: {FAILS_ALLOWED} wrong codes in {FAILS_WINDOW // 60} minutes; no code is checked until {clock(held)}")
            until = unlock(rest, now, session)
        if not until:
            syslog.syslog(f"from={caller} wrong or used code")
            notify("the coding bot sent a wrong or already used root code (ops unlock).")
            fail("refused: wrong or already used code")
        syslog.syslog(f"from={caller} root unlocked until {until} for session {session}")
        notify(f"root unlocked for the coding bot until {clock(until)}, session {session} only (ops).")
        print(f"root unlocked until {clock(until)} for this session ({session})")
        return
    if head == "lock" and not rest:
        save("until", "0")
        print("root locked")
        return
    if head in ("", "help"):
        fail(USAGE)
    if head in READ or head in ("status", "top", "logs", "inspect", "journal", "unit", "quota"):
        read(head, rest.split(), now)
    if not unlocked_until(now):
        fail("root is locked: ask the owner for a 6-digit code, then `ops <node> unlock <code>`")
    if not session or state("session") != session:
        fail("root is unlocked for another chat session: ask the owner for a code in this one")
    if head in ("github", "cloudflare"):
        api(head, rest)
    os.environ.pop("SSH_ORIGINAL_COMMAND", None)
    os.environ["HOME"] = "/root"
    os.chdir("/root")
    os.execvp("bash", ["bash", "-c", rest if head == "root" else command])


if __name__ == "__main__":
    main()
