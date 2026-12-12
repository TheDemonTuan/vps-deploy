"""Run the real shell control flow with temporary storage and no remote services."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

PLATFORM = Path(__file__).resolve().parents[1] / 'platform'


def function(file, name):
    text = (PLATFORM / file).read_text()
    start = text.index(name + '() {')
    return text[start:text.index('\n}', start) + 2]


class BackupHealth(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def shell(self, script, **env):
        return subprocess.run(['bash', '-c', 'set -euo pipefail\n' + script], cwd=self.root,
                              env={'PATH': os.environ['PATH'], **env}, capture_output=True, text=True)

    def test_failed_level_zero_does_not_renew(self):
        level = function('sync/relay.sh', 'level0').replace('/relay/', './')
        stamp = self.root / 'at'
        stamp.write_text('123')
        for outcome in ('1', '0'):
            result = self.shell('src=test\nmirror() { return "$RC"; }\n' + level + '\nlevel0 || true', RC=outcome)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stamp.read_text() == '123', outcome == '1')

    def test_writer_baseline_needs_sealed_position_and_edge_receipt(self):
        (self.root / 'writer-epoch').write_text('8')
        (self.root / 'role').write_text('primary')
        (self.root / 'write-quorum.json').write_text('{"key":"' + 'a' * 64 + '"}')
        script = '''volume=. LEASE_URL=mock lease='{"epoch":8,"floor":{"epoch":7}}'
curl() {
  if [[ "$*" == *--unix-socket* ]]; then printf '{"txid":42,"replicated_txid":%s}' "$SYNC"; return; fi
  grep -q 'Authorization: Bearer ' || return 1
  printf '%s' "$*" >attempt; printf '%s' "$STATUS"
}
''' + function('peer/peer.sh', 'writer_sync') + '\nwriter_sync'
        self.assertNotEqual(self.shell(script, SYNC='41', STATUS='204').returncode, 0)
        self.assertFalse((self.root / 'attempt').exists())
        self.assertNotEqual(self.shell(script, SYNC='42', STATUS='409').returncode, 0)
        result = self.shell(script, SYNC='42', STATUS='204')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('{"op":"confirm","epoch":8,"txid":"000000000000002a"}', (self.root / 'attempt').read_text())

    def test_retention_only_expires_old_automatic_snapshots(self):
        backups = self.root / 'backups'
        backups.mkdir()
        for name in ('daily-old.db', 'pre-release-old.db', 'manual.db', 'pre-release-new.db'):
            path = backups / name
            path.touch()
            if 'new' not in name:
                os.utime(path, (1, 1))
        cleanup = next(line for line in (PLATFORM / 'peer/peer.sh').read_text().splitlines()
                       if 'find "$volume/backups"' in line)
        result = self.shell(cleanup, volume='.')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in backups.iterdir()), ['manual.db', 'pre-release-new.db'])

    def test_snapshot_failure_stops_increments_but_not_daily_copy(self):
        mirror = yaml.safe_load((PLATFORM / 'litestream/compose.yml').read_text())['services']['mirror']
        for level in ('0', '9'):
            (self.root / level).mkdir()
        (self.root / '9' / 'snapshot').touch()
        command = mirror['command'][0].replace('$$', '$').replace('/replica/mc-hub-api/ltx', '.').replace('/tmp/', './')
        health = mirror['healthcheck']['test'][1].replace('$$', '$').replace('/tmp/', './')
        for rc in ('1', '0'):
            result = self.shell('rclone() { echo "$1 $2" >>calls; if [ "$1" = sync ]; then return "$RC"; fi; }\nsleep() { exit 0; }\n' + command, RC=rc)
            self.assertEqual(result.returncode, 0, result.stderr)
            if rc == '1':
                self.assertEqual((self.root / 'calls').read_text().splitlines(), ['sync ./9', 'copy /data/backups'])
            self.assertEqual(self.shell(health).returncode, int(rc))
        (self.root / 'backup-ok').write_text('1')
        self.assertNotEqual(self.shell(health).returncode, 0)

    def test_oci_outage_keeps_both_dumps_and_retry_does_not_reset_age(self):
        (self.root / 'oci-backup-url').write_text('mock')
        script = '''NODE=n1
docker() { if [ "$3" = psql ]; then printf 'a\\nb\\n'; else echo dump; fi; }
curl() { if [[ "$*" == *-T* ]]; then cat >/dev/null; return "$RC"; fi; }
''' + (PLATFORM / 'postgres/backup.sh').read_text().replace('. /etc/platform/peer.env', '').replace('/etc/platform/', './').replace('/var/lib/platform-postgres-backups', '.')
        self.assertNotEqual(self.shell(script, RC='1').returncode, 0)
        dumps = sorted(self.root.glob('*.dump'))
        self.assertEqual(len(dumps), 2)
        self.assertFalse((self.root / 'ok').exists())
        stamp = int(dumps[0].stat().st_mtime) - 3600
        os.utime(dumps[0], (stamp, stamp))
        for _ in range(2):
            result = self.shell(script, RC='0')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(int((self.root / 'ok').read_text()), stamp)
