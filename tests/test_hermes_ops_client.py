"""ops (platform/hermes/ops.sh), the boss agent's client: a copy run against a stub `ssh` that never
connects anywhere (TEST-NET addresses, a policy directory of the test's own). Concurrency is shown by
file barriers in the stub, not by timing: a call waits until the wanted number of calls have started,
and gives up after a guard far longer than starting a few processes takes."""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'platform/hermes/ops.sh').read_text()
SHELL = shutil.which('dash') or 'sh'  # the agent container's /bin/sh is dash

STUB = r'''#!/bin/bash
# ssh stand-in: records the call and answers from the fixture; never opens a connection.
f=$OPS_STUB
ip=${@: -2:1}
ip=${ip#hermes-ops@}
shopt -s nullglob
ms() { local t=${EPOCHREALTIME/[.,]/}; echo $((t / 1000)); }
printf '%s\n' "$*" >>"$f/args"
printf '%s %s\n' "$ip" "$(cat "/proc/$PPID/comm")" >>"$f/parents"
mode=$(cat "$f/mode/$ip" 2>/dev/null)
case $mode in
refuse)
  echo "ssh: connect to host $ip port 22: Connection refused" >&2
  exit 255
  ;;
hang)  # a node that answers, then hangs and ignores SIGTERM
  echo "partial $ip"
  echo "partial-err $ip" >&2
  trap '' TERM
  exec sleep "$(cat "$f/hang")"
  ;;
rewrite) printf 'n9 192.0.2.9\n' >"$f/policy/ops-nodes" ;;
hold)  # started, then waits for the test's release file (or the guard)
  touch "$f/started/$ip"
  end=$(($(ms) + $(cat "$f/guard")))
  until [ -e "$f/release" ] || [ "$(ms)" -ge "$end" ]; do sleep 0.01; done
  exit 0
  ;;
esac
mkdir "$f/live/$ip"
live=("$f/live"/*)
echo "${#live[@]}" >>"$f/peak"
touch "$f/started/$ip"
end=$(($(ms) + $(cat "$f/guard")))
want=$(cat "$f/barrier" 2>/dev/null || echo 0)
while started=("$f/started"/*); [ "${#started[@]}" -lt "$want" ]; do
  [ "$(ms)" -lt "$end" ] || { echo "expired $ip" >>"$f/log"; break; }
  sleep 0.01
done
if [ "$mode" = last ]; then  # finish after the others
  end=$(($(ms) + $(cat "$f/guard")))
  while ended=("$f/ended"/*); [ "${#ended[@]}" -lt "$(cat "$f/last")" ]; do
    [ "$(ms)" -lt "$end" ] || { echo "expired-last $ip" >>"$f/log"; break; }
    sleep 0.01
  done
fi
rmdir "$f/live/$ip"
echo "out $ip"
echo "err $ip" >&2
touch "$f/ended/$ip"
echo "$ip" >>"$f/finished"
'''


class OpsClient(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.f = Path(self._dir.name)
        for d in ('bin', 'policy', 'mode', 'live', 'started', 'ended', 'tmp'):
            (self.f / d).mkdir()
        stub = self.f / 'bin/ssh'
        stub.write_text(STUB)
        stub.chmod(0o755)
        (self.f / 'guard').write_text('3000')  # ms; only a broken (serial) client ever waits it out
        (self.f / 'hang').write_text('20')  # s; a hung node outlasts the short test deadline by far
        self.env = {'PATH': f'{self.f}/bin:{os.environ["PATH"]}', 'OPS_STUB': str(self.f),
                    'HERMES_SESSION_ID': 'chat-test', 'TMPDIR': str(self.f / 'tmp'), 'LC_ALL': 'C'}
        # The stub, not a real ssh, answers every call.
        self.assertEqual(shutil.which('ssh', path=self.env['PATH']), str(stub))
        self.script = self.copy()

    def tearDown(self):
        self._dir.cleanup()

    def copy(self, deadline=None, grace=None):
        """ops.sh with the test's policy directory (never the real inventory), and shorter limits if asked."""
        subs = [('\ndir=/etc/hermes-policy\n', f'\ndir={self.f}/policy\n')]
        if deadline is not None:
            subs.append(('\ndeadline=60\n', f'\ndeadline={deadline}\n'))
        if grace is not None:
            subs.append(('\ngrace=5\n', f'\ngrace={grace}\n'))
        text = SOURCE
        for old, new in subs:
            self.assertEqual(text.count(old), 1, f'ops.sh should have exactly one {old.strip()!r} line')
            text = text.replace(old, new)
        path = self.f / 'ops.sh'
        path.write_text(text)
        return path, text

    def fleet(self, count):
        nodes = [(f'n{i}', f'192.0.2.{i}') for i in range(1, count + 1)]
        (self.f / 'policy/ops-nodes').write_text(''.join(f'{n} {ip}\n' for n, ip in nodes))
        return nodes

    def mode(self, ip, value):
        (self.f / 'mode' / ip).write_text(value)

    def ops(self, *args):
        """Runs the copy; returns (exit, stdout, stderr, seconds). Kills what is left after 90 s."""
        start = time.monotonic()
        p = subprocess.Popen([SHELL, str(self.script[0]), *args], env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            out, err = p.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            self.fail(f'ops {" ".join(args)} still running after 90 s')
        return p.returncode, out, err, time.monotonic() - start

    def lines(self, name):
        path = self.f / name
        return path.read_text().splitlines() if path.exists() else []

    def calls(self):
        return sorted(re.search(r'hermes-ops@(\S+)', line).group(1) for line in self.lines('args'))

    def headers(self, out):
        return [line for line in out.splitlines() if line.startswith('==')]

    # Read-only fan-out

    def test_reads_run_five_at_once_and_never_six(self):
        nodes = self.fleet(6)
        (self.f / 'barrier').write_text('5')  # released by five live calls; a sixth is never needed
        rc, out, err, _ = self.ops('all', 'containers')
        self.assertEqual(self.lines('log'), [], 'five calls should have been live together')
        self.assertEqual(max(int(n) for n in self.lines('peak')), 5)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.headers(out), [f'== {n}' for n, _ in nodes])
        self.assertEqual(self.calls(), sorted(ip for _, ip in nodes))  # once each: no retry

    def test_blocks_follow_inventory_order_not_finish_order(self):
        nodes = self.fleet(5)
        (self.f / 'barrier').write_text('5')
        self.mode('192.0.2.1', 'last')
        (self.f / 'last').write_text('4')
        rc, out, err, _ = self.ops('all', 'status')
        self.assertEqual(self.lines('finished')[-1], '192.0.2.1', 'n1 should finish last')
        self.assertEqual(rc, 0, err)
        expected = []
        for n, ip in nodes:
            expected += [f'== {n}', f'out {ip}']
        self.assertEqual(out.splitlines(), expected)
        self.assertEqual(err.splitlines(), [f'err {ip}' for _, ip in nodes])

    def test_a_refused_node_is_named_and_the_others_still_report(self):
        nodes = self.fleet(5)
        self.mode('192.0.2.2', 'refuse')
        rc, out, err, _ = self.ops('all', 'containers')
        self.assertEqual(rc, 1)
        self.assertEqual(self.headers(out), ['== n1', '== n2 (exit 255)', '== n3', '== n4', '== n5'])
        for _, ip in nodes:
            if ip != '192.0.2.2':
                self.assertIn(f'out {ip}', out)
        self.assertIn('ssh: connect to host 192.0.2.2 port 22: Connection refused', err.splitlines())
        self.assertEqual(err.splitlines()[-1], 'ops: failed on n2 (exit 255)')
        self.assertEqual(self.calls(), sorted(ip for _, ip in nodes))  # the refused node is not retried

    def test_a_hung_node_is_cut_after_deadline_and_grace_keeping_its_partial_output(self):
        self.script = self.copy(deadline=1, grace=1)
        self.fleet(3)
        self.mode('192.0.2.2', 'hang')
        rc, out, err, seconds = self.ops('all', 'containers')
        # 1 s deadline + 1 s grace; the hung stub alone would take 20 s.
        self.assertLess(seconds, 10)
        self.assertEqual(rc, 1)
        status = re.fullmatch(r'== n2 \(exit (\d+)\)', self.headers(out)[1])
        self.assertIsNotNone(status, out)
        self.assertIn(status.group(1), ('124', '137'))  # what timeout returns; not proof by itself
        self.assertEqual(out.splitlines()[out.splitlines().index(status.group(0)) + 1], 'partial 192.0.2.2')
        self.assertIn('partial-err 192.0.2.2', err.splitlines())
        self.assertIn('out 192.0.2.3', out)
        self.assertEqual(err.splitlines()[-1], f'ops: failed on n2 (exit {status.group(1)})')

    def test_one_inventory_snapshot_serves_the_calls_and_the_report(self):
        nodes = self.fleet(5)
        (self.f / 'barrier').write_text('5')
        self.mode('192.0.2.1', 'rewrite')  # ops-nodes changes while the calls run
        rc, out, err, _ = self.ops('all', 'ports')
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.calls(), sorted(ip for _, ip in nodes))
        self.assertEqual(self.headers(out), [f'== {n}' for n, _ in nodes])

    def test_an_empty_inventory_is_an_error_not_an_empty_fleet(self):
        (self.f / 'policy/ops-nodes').write_text('')
        rc, out, err, _ = self.ops('all', 'containers')
        self.assertNotEqual(rc, 0)
        self.assertIn('no nodes', err)
        self.assertEqual(out, '')

    def test_a_missing_inventory_is_an_error(self):
        rc, out, err, _ = self.ops('all', 'containers')
        self.assertNotEqual(rc, 0)
        self.assertNotEqual(err, '')
        self.assertEqual((out, self.lines('args')), ('', []))

    def test_no_place_to_capture_results_is_an_error_before_any_call(self):
        self.fleet(3)
        self.env['TMPDIR'] = str(self.f / 'missing')
        rc, out, err, _ = self.ops('all', 'containers')
        self.assertNotEqual(rc, 0)
        self.assertNotEqual(err, '')
        self.assertEqual((out, self.lines('args')), ('', []))

    def test_a_stopped_fan_out_leaves_no_output_behind(self):
        self.fleet(3)
        (self.f / 'guard').write_text('20000')  # the held calls end on release, long before this
        for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
            for marker in (self.f / 'started').iterdir():
                marker.unlink()
            (self.f / 'release').unlink(missing_ok=True)
            for left in (self.f / 'tmp').iterdir():  # a failed earlier signal's leftovers
                shutil.rmtree(left)
            for i in (1, 2, 3):
                self.mode(f'192.0.2.{i}', 'hold')
            with self.subTest(signal=sig.name):
                p = subprocess.Popen([SHELL, str(self.script[0]), 'all', 'containers'], env=self.env,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     text=True, start_new_session=True)
                try:
                    until = time.monotonic() + 10
                    while len(list((self.f / 'started').iterdir())) < 3 and time.monotonic() < until:
                        time.sleep(0.01)
                    self.assertEqual(len(list((self.f / 'started').iterdir())), 3, 'all three calls should run')
                    self.assertEqual(len(list((self.f / 'tmp').iterdir())), 1, 'the fan-out keeps one private dir')
                    p.send_signal(sig)  # the parent only: its calls are held, not signalled
                    self.assertEqual(p.wait(timeout=10), code)
                    self.assertEqual(list((self.f / 'tmp').iterdir()), [])
                finally:
                    (self.f / 'release').touch()
                    try:
                        p.communicate(timeout=30)  # the held calls end once released and close the pipes
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)
                        p.communicate()

    # Everything else stays as it was

    def test_every_call_keeps_the_pinned_host_key_and_the_session(self):
        self.fleet(3)
        self.ops('all', 'containers')
        self.ops('n3', 'status')
        self.ops('all', 'lock')
        policy = self.f / 'policy'
        for line in self.lines('args'):
            self.assertRegex(line, rf'^-i {policy}/boss-key -o UserKnownHostsFile={policy}/boss-known-hosts '
                                   r'-o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=10 '
                                   r'-o LogLevel=ERROR -o SendEnv=HERMES_OPS_SESSION hermes-ops@192\.0\.2\.\d ')
        self.assertEqual(len(self.lines('args')), 7)

    def test_other_verbs_stay_one_node_after_the_other_without_a_deadline(self):
        self.fleet(2)
        (self.f / 'barrier').write_text('2')
        (self.f / 'guard').write_text('500')
        for verb in (['unlock', '123456'], ['lock'], ['quota'], ['root', 'true'], ['uptime']):
            for name in ('peak', 'parents', 'args'):
                (self.f / name).unlink(missing_ok=True)
            for marker in (self.f / 'started').iterdir():
                marker.unlink()
            with self.subTest(verb=verb[0]):
                rc, out, _, _ = self.ops('all', *verb)
                self.assertEqual(rc, 0)
                self.assertEqual(out.splitlines(), ['== n1', 'out 192.0.2.1', '== n2', 'out 192.0.2.2'])
                self.assertEqual(self.lines('peak'), ['1', '1'])
                self.assertNotIn('timeout', ' '.join(self.lines('parents')))

    def test_a_single_node_call_is_unchanged(self):
        self.fleet(3)
        rc, out, err, _ = self.ops('n3', 'status')
        self.assertEqual((rc, out, err), (0, 'out 192.0.2.3\n', 'err 192.0.2.3\n'))
        self.mode('192.0.2.2', 'refuse')
        rc, out, _, _ = self.ops('n2', 'status')
        self.assertEqual((rc, out), (255, ''))


if __name__ == '__main__':
    unittest.main()
