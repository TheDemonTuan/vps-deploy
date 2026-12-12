import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRAIN = ROOT / 'platform/orca/drain.sh'

# docker, systemctl and systemd-run stand-ins: each call goes to $LOG. The server runs; `agent list`
# reports the states of $STATES (one per line, consumed one call at a time, the last one repeats);
# no terminal is open unless $TERMINALS; the Compose file wants hash $WANT, the container has $HAVE.
STUBS = {
    'docker': '''#!/bin/sh
echo "docker $*" >>"$LOG"
case "$*" in
  *"{{.State.Running}}"*) echo true ;;
  *"config-hash"*) echo "$HAVE" ;;
  *"agent list"*)
    s=$(head -n 1 "$STATES"); [ "$(wc -l <"$STATES")" -gt 1 ] && sed -i 1d "$STATES"
    echo "{\\"result\\": {\\"agents\\": [{\\"state\\": \\"done\\"}, {\\"state\\": \\"$s\\"}]}}" ;;
  *"terminal list"*) echo "{\\"result\\": {\\"terminals\\": [${TERMINALS:-}]}}" ;;
  "compose config --hash "*) echo "$4 $WANT" ;;
esac
''',
    'systemctl': '#!/bin/sh\necho "systemctl $*" >>"$LOG"\nexit "$ACTIVE"\n',
    'systemd-run': '#!/bin/sh\necho "systemd-run $*" >>"$LOG"\n',
    'sleep': '#!/bin/sh\necho "sleep $*" >>"$LOG"\n',
}


class OrcaDrain(unittest.TestCase):
    def run_drain(self, *args, states=('done',), want='a', have='a', active='3', terminals='', timeout=10):
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in STUBS.items():
                stub = Path(tmp, name)
                stub.write_text(body)
                stub.chmod(0o755)
            Path(tmp, 'states').write_text('\n'.join(states) + '\n')
            log = Path(tmp, 'log')
            env = dict(os.environ, PATH=f'{tmp}:{os.environ["PATH"]}', LOG=str(log), STATES=str(Path(tmp, 'states')),
                       WANT=want, HAVE=have, ACTIVE=active, TERMINALS=terminals)
            out = subprocess.run([str(DRAIN), *args], env=env, check=True, timeout=timeout, capture_output=True, text=True).stdout
            return (log.read_text().splitlines() if log.exists() else []), out

    def test_later_hands_the_cycle_to_a_systemd_unit(self):
        calls, _ = self.run_drain('later', 'orca')
        self.assertEqual(calls, [
            'systemctl is-active -q orca-drain-orca',
            f'systemd-run -q --collect --unit=orca-drain-orca --working-directory={DRAIN.parent} {DRAIN} cycle orca',
        ])

    def test_later_leaves_a_pending_unit_alone(self):
        calls, _ = self.run_drain('later', 'orca', active='0')
        self.assertEqual(calls, ['systemctl is-active -q orca-drain-orca'])

    def test_cycle_restarts_after_two_idle_checks_when_its_service_is_unchanged(self):
        calls, _ = self.run_drain('cycle', 'orca')
        self.assertEqual([c for c in calls if c.startswith('sleep')], ['sleep 60'])
        self.assertEqual(calls[-1], 'docker restart orca')

    def test_cycle_recreates_when_its_service_changed(self):
        calls, _ = self.run_drain('cycle', 'orca', want='b')
        self.assertEqual(calls[-1], 'docker compose up -d orca')

    def test_cycle_waits_for_working_and_waiting_agents_and_starts_counting_again(self):
        # busy, idle, busy (a new turn), idle, idle: the first quiet check does not count.
        calls, out = self.run_drain('cycle', 'orca', states=('working', 'done', 'waiting', 'done', 'done'))
        self.assertEqual(len([c for c in calls if c.startswith('sleep')]), 4)
        self.assertIn('waiting: 1 agents at work, 0 terminals open', out)
        self.assertEqual(calls[-1], 'docker restart orca')

    def test_cycle_waits_while_a_terminal_is_open(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_drain('cycle', 'orca', terminals='{}', timeout=2)


if __name__ == '__main__':
    unittest.main()
