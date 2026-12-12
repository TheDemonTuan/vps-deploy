#!/usr/bin/env python3
"""Roll one app out to its registered hosts one at a time: the deploy action's orchestrator.

Order is the registry's: `host` first (mc-hub-api's writer, whose migrations the replicas then
receive), then `replica_hosts`. Each host swaps its own containers without downtime and must prove
the new release through ssh-request.py (status complete, healthy route, image and platform) before
the next host starts. A failed deploy stops there: that host keeps its old release (its engine
reverts itself) and the hosts already moved are rolled back, newest first, so readers never stay
split across two builds. Arguments are ssh-request.py's; without --host, every registered host.

A deploy to several hosts of an app with registry `verify` paths is gated after its first host: the
node's read-only verify op (lib/route.py verify) before the deploy, right after it proved, and
OBSERVE_SECONDS later must show no error status, no latency regression and, given enough organic
traffic, a low 5xx ratio; otherwise that host rolls back and no other host moves."""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from core import app_hosts, app_registration  # noqa: E402

REQUEST = ROOT / "scripts/ssh-request.py"
OBSERVE_SECONDS = 120
MIN_REQUESTS = 50
MAX_ERROR_RATIO = 0.01
OK = {200}


def proved_after_disconnect(command, request_id, image, platform_ref):
    """A disconnected runner does not cancel the host. Re-read its receipt, never resubmit here."""
    try:
        reply = subprocess.run(command, capture_output=True, text=True, timeout=60, check=True)
        status = json.loads(reply.stdout.strip().splitlines()[-1])
        active = status['active']
        return (status['request_id'] == active['request_id'] == request_id and
                status['status'] == status['phase'] == 'complete' and status['healthy'] is True and
                status['configured_generation'] == status['observed_generation'] and
                active['image'] == status['image'] == image and
                active['platform_ref'] == status['platform_ref'] == platform_ref)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return False


def rollout(hosts, operation, run, gate=None):
    """run(host, operation) -> True once the host proved it. gate(host), once, after a deploy's first
    host proved (several hosts only): anything but True, an error included, rolls that host back and
    moves no other. Returns the host that failed (None when all succeeded) and, after a failed
    deploy, each moved host's rollback result, newest first."""
    moved = []
    for host in hosts:
        if run(host, operation):
            moved.append(host)
            if gate and operation == "deploy" and len(hosts) > 1 and len(moved) == 1 and not promoted(gate, host):
                return host, {host: run(host, "rollback")}
            continue
        return host, ({h: run(h, "rollback") for h in reversed(moved)} if operation == "deploy" else {})
    return None, {}


def promoted(gate, host):
    try:
        return gate(host) is True
    except Exception:  # an undecided gate never promotes
        return False


def decide(before, proved, after):
    """Promotion verdict from three verify answers of the first host -> (passed, reason). Each is
    {"samples": {path: [[code, ms], ...]}, "counters": {"requests", "errors"} or None}: before the
    deploy, right after it proved, and OBSERVE_SECONDS later."""
    paths = set(before["samples"])
    if set(proved["samples"]) != paths or set(after["samples"]) != paths:
        return False, "verify paths changed between samples"
    if not paths or any(not answer["samples"][path] for answer in (before, proved, after) for path in paths):
        return False, "missing samples"
    for answer in (proved, after):
        for path, samples in sorted(answer["samples"].items()):
            for code, _ in samples:
                if code not in OK:
                    return False, "%s answered %s" % (path, code or "nothing (timeout)")
    for path in sorted(paths):
        baseline = [ms for code, ms in before["samples"][path] if code in OK]
        if baseline:
            limit = max(2 * max(baseline), max(baseline) + 250)
            slowest = max(ms for _, ms in after["samples"][path])
            if slowest > limit:
                return False, "%s took %d ms (before %d ms, limit %d ms)" % (path, slowest, max(baseline), limit)
    start, end = proved["counters"], after["counters"]
    if start is None or end is None or end["requests"] < start["requests"] or end["errors"] < start["errors"]:
        return True, "synthetic only: node counters unavailable or reset"
    # The node counts the proved call's own samples too.
    organic = end["requests"] - start["requests"] - sum(len(samples) for samples in proved["samples"].values())
    errors = end["errors"] - start["errors"]
    if organic < MIN_REQUESTS:
        return True, "synthetic only: %d organic requests in %d s" % (organic, OBSERVE_SECONDS)
    if errors > MAX_ERROR_RATIO * organic:
        return False, "organic 5xx %d/%d" % (errors, organic)
    return True, "organic %d requests, %d 5xx" % (organic, errors)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--host", default="")
    parser.add_argument("--operation", required=True)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--image", default="")
    parser.add_argument("--platform-ref", required=True)
    args, rest = parser.parse_known_args()
    rest += ['--platform-ref', args.platform_ref]
    registration = app_registration(ROOT, args.app)
    hosts = [args.host] if args.host else app_hosts(registration)
    if len(hosts) > 1 and os.environ.get("DEPLOY_HOST"):
        raise SystemExit("DEPLOY_HOST names one machine: unset it, or pass the host")
    notes = []

    def note(line):
        print(line, flush=True)
        notes.append(line)

    def report(outcome):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("".join("\n" + line + "\n" for line in notes) + "\n**Rollout** " + outcome + "\n")

    def probe(host, number):
        command = [sys.executable, str(REQUEST), "--app", args.app, "--host", host, "--operation", "verify",
                   "--request-id", "%s-verify-%d" % (args.request_id, number), *rest]
        answer = subprocess.run(command, capture_output=True, text=True, check=False)
        if answer.returncode:
            raise RuntimeError("verify on %s failed: %s" % (host, answer.stderr.strip()[-300:]))
        return json.loads(answer.stdout.strip().splitlines()[-1])["verify"]

    gate = None
    if args.operation == "deploy" and len(hosts) == 1:
        note("**Promotion gate** n/a (one host)")
    elif args.operation == "deploy" and "verify" not in registration:
        note("**Promotion gate** not configured (registry verify)")
    elif args.operation == "deploy":
        # An unhealthy first host refuses the whole rollout; a fix goes out host by host (--host).
        try:
            before = probe(hosts[0], 0)
        except (RuntimeError, ValueError, KeyError, IndexError) as error:
            note("::error::promotion gate baseline unavailable; nothing deployed: %s" % error)
            report("%s: deploy not started" % args.app)
            sys.exit(1)

        def gate(host):
            try:
                proved = probe(host, 1)
                time.sleep(OBSERVE_SECONDS)
                passed, reason = decide(before, proved, probe(host, 2))
            except Exception as error:  # undecided: the first host rolls back
                passed, reason = False, "undecided: %s" % error
            note("**Promotion gate** %s: %s: %s" % (host, "pass" if passed else "fail", reason))
            if not passed:
                note("image rollback on %s does not undo its schema or data" % host)
            return passed

    def run(host, operation):
        suffix = "" if operation == args.operation else "-" + operation
        command = [sys.executable, str(REQUEST), "--app", args.app, "--host", host, "--operation", operation,
                   "--request-id", args.request_id + suffix, *rest]
        if operation == "deploy":
            command += ["--image", args.image]
        print("::group::%s %s %s" % (args.app, operation, host), flush=True)
        ok = subprocess.run(command, check=False).returncode == 0
        if not ok and operation == 'deploy':
            status = [sys.executable, str(REQUEST), '--app', args.app, '--host', host, '--operation', 'status',
                      '--request-id', args.request_id, *rest]
            ok = proved_after_disconnect(status, args.request_id, args.image, args.platform_ref)
            if ok:
                note('Recovered strict deployment proof on %s for %s' % (host, args.request_id))
            else:
                note('::error::%s: could not prove %s; verify this host manually before retrying. No blind rollback.' % (host, args.request_id))
        print("::endgroup::", flush=True)
        return ok

    failed, rolled_back = rollout(hosts, args.operation, run, gate)
    if failed is None:
        outcome = "%s: %s proved on %s" % (args.app, args.operation, ", ".join(hosts))
    else:
        outcome = "%s: %s failed on %s%s" % (args.app, args.operation, failed, "".join(
            "; rolled back %s: %s" % (host, "ok" if ok else "FAILED, recover it by hand")
            for host, ok in rolled_back.items()))
    print(outcome if failed is None else "::error::" + outcome, flush=True)
    report(outcome)
    if failed is not None:
        sys.exit(1)


if __name__ == "__main__":
    main()
