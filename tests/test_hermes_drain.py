import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRAIN = ROOT / 'platform/hermes/drain.sh'

# docker, systemctl and systemd-run stand-ins: each call goes to $LOG; the gateway runs as pid 123,
# the Compose file wants hash $WANT, the container has $HAVE, a pending unit exists when $ACTIVE=0.
STUBS = {
    'docker': '''#!/bin/sh
echo "docker $*" >>"$LOG"
case "$*" in
  *" sed "*) echo 123 ;;
  "compose config --hash "*) echo "$4 $WANT" ;;
  "container inspect "*) echo "$HAVE" ;;
esac
''',
    'systemctl': '#!/bin/sh\necho "systemctl $*" >>"$LOG"\nexit "$ACTIVE"\n',
    'systemd-run': '#!/bin/sh\necho "systemd-run $*" >>"$LOG"\n',
}


class HermesDrain(unittest.TestCase):
    def run_drain(self, *args, want='a', have='a', active='3', relative=False):
        # relative: the way the role calls it, `./drain.sh` from its own directory.
        drain, cwd = ('./drain.sh', DRAIN.parent) if relative else (str(DRAIN), None)
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in STUBS.items():
                stub = Path(tmp, name)
                stub.write_text(body)
                stub.chmod(0o755)
            log = Path(tmp, 'log')
            env = dict(os.environ, PATH=f'{tmp}:{os.environ["PATH"]}', LOG=str(log), WANT=want, HAVE=have, ACTIVE=active)
            subprocess.run([drain, *args], cwd=cwd, env=env, check=True, timeout=10)
            return log.read_text().splitlines() if log.exists() else []

    def test_later_hands_the_cycle_to_a_systemd_unit(self):
        calls = self.run_drain('later', 'hermes')
        self.assertEqual(calls, [
            'systemctl is-active -q hermes-drain-hermes',
            f'systemd-run -q --collect --unit=hermes-drain-hermes --working-directory={DRAIN.parent} {DRAIN} cycle hermes',
        ])

    def test_later_called_as_the_role_does_gives_the_unit_absolute_paths(self):
        calls = self.run_drain('later', 'hermes', relative=True)
        self.assertEqual(calls[-1], f'systemd-run -q --collect --unit=hermes-drain-hermes --working-directory={DRAIN.parent} {DRAIN} cycle hermes')

    def test_later_leaves_a_pending_unit_alone(self):
        calls = self.run_drain('later', 'hermes', active='0')
        self.assertEqual(calls, ['systemctl is-active -q hermes-drain-hermes'])

    def test_cycle_restarts_once_idle_when_its_service_is_unchanged(self):
        calls = self.run_drain('cycle', 'hermes')
        self.assertIn('/command/s6-svwait -D -t 1800000', calls[3])
        self.assertEqual(calls[-1], 'docker restart hermes')
        self.assertFalse([c for c in calls if c.startswith('docker compose up')])

    def test_cycle_recreates_once_idle_when_its_service_changed(self):
        calls = self.run_drain('cycle', 'hermes', want='b')
        self.assertIn('/command/s6-svwait -D -t 1800000', calls[3])
        self.assertEqual(calls[-1], 'docker compose up -d hermes')
        self.assertNotIn('docker restart hermes', calls)


if __name__ == '__main__':
    unittest.main()
