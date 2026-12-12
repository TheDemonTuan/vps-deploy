import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / 'platform/orca/ops.sh'

# ssh stand-in: logs its arguments, then runs the node's command line as `sudo` would hand it to bash
# (sudo -n dropped), so the quoting is checked by a real shell.
SSH = '''#!/bin/sh
for a in "$@"; do printf '%s\\n' "$a"; done >"$LOG"
for last; do :; done
eval "${last#sudo -n }"
'''


class OrcaOps(unittest.TestCase):
    def ops(self, *args, stdin=''):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'ssh').write_text(SSH)
            Path(tmp, 'ssh').chmod(0o755)
            Path(tmp, 'docker').write_text('#!/bin/sh\nprintf "%s\\n" docker "$@"\n')
            Path(tmp, 'docker').chmod(0o755)
            Path(tmp, 'ops-nodes').write_text('n1-oci-sin1-arm-4c24g 192.0.2.1\nn6-hdz-bom-x86-12c24g 172.31.242.1\n')
            log = Path(tmp, 'log')
            env = dict(os.environ, PATH=f'{tmp}:{os.environ["PATH"]}', LOG=str(log), OPS_POLICY=tmp)
            out = subprocess.run(['sh', str(OPS), *args], env=env, input=stdin, capture_output=True, text=True, timeout=10)
            return out, (log.read_text().splitlines() if log.exists() else []), tmp

    def test_root_logs_in_as_orca_ops_with_its_own_key_and_keeps_quotes(self):
        out, ssh, tmp = self.ops('n6', 'root', "printf '%s|' \"it's\" a")
        self.assertEqual(out.stdout, "it's|a|")
        self.assertIn('orca-ops@172.31.242.1', ssh)
        self.assertIn(f'{tmp}/ops-key', ssh)
        self.assertIn(f'UserKnownHostsFile={tmp}/ops-known-hosts', ssh)
        self.assertFalse([a for a in ssh if 'hermes' in a.lower()])

    def test_root_passes_stdin(self):
        out, _, _ = self.ops('n1', 'root', 'bash -s', stdin='echo from-stdin\n')
        self.assertEqual(out.stdout, 'from-stdin\n')

    def test_reads_become_their_commands(self):
        out, _, _ = self.ops('n1', 'logs', "web'x", '50')
        self.assertEqual(out.stdout.splitlines(), ['docker', 'logs', '--timestamps', '--tail', '50', "web'x"])
        _, ssh, _ = self.ops('n1', 'journal', 'sshd')
        self.assertIn("journalctl --no-pager -n", ssh[-1])
        self.assertIn('-u', ssh[-1])

    def test_an_unknown_request_never_reaches_the_node(self):
        out, ssh, _ = self.ops('n1', 'unlock', '123456')
        self.assertEqual(out.returncode, 2)
        self.assertEqual(ssh, [])

    def test_an_unknown_node_is_refused(self):
        out, _, _ = self.ops('n9', 'status')
        self.assertEqual(out.returncode, 2)
        self.assertIn('unknown node n9', out.stderr)


if __name__ == '__main__':
    unittest.main()
