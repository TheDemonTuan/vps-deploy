"""platform/edge/bouncer-plugin.sh: Traefik's bouncer plugin is the pinned upstream commit with the local patch."""
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'platform/edge/bouncer-plugin.sh'
PATCH = ROOT / 'platform/edge/bouncer-plugin.patch'
# The URL roles/edge downloads.
URL = 'https://codeload.github.com/maxlerebourg/crowdsec-bouncer-traefik-plugin/tar.gz/{}'


def run(tarball, patch, dest, env=None):
    return subprocess.run(['bash', str(SCRIPT), str(tarball), str(patch), str(dest)], capture_output=True, text=True, env=env)


def one_file_tarball(path):
    """A GitHub-style archive: one top directory holding a.txt = "one"."""
    with tarfile.open(path, 'w:gz') as tar:
        member = tarfile.TarInfo('plugin-0123/a.txt')
        member.size = 4
        tar.addfile(member, io.BytesIO(b'one\n'))


class BouncerPlugin(unittest.TestCase):
    def test_diff_failure_leaves_plugin_alone(self):
        # diff exit 2 (no diffutils, an unreadable file) is not "differs": treating it so would
        # replace the plugin and restart Traefik on every run.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tarball, patch = tmp / 'plugin.tar.gz', tmp / 'good.patch'
            one_file_tarball(tarball)
            patch.write_text('--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+two\n')
            fake = tmp / 'bin/diff'
            fake.parent.mkdir()
            fake.write_text('#!/bin/sh\nexit 2\n')
            fake.chmod(0o755)
            env = {**os.environ, 'PATH': f'{fake.parent}{os.pathsep}{os.environ["PATH"]}'}
            dest = tmp / 'src/plugin'
            dest.mkdir(parents=True)
            (dest / 'a.txt').write_text('old\n')

            failed = run(tarball, patch, dest, env)
            self.assertNotEqual(failed.returncode, 0)
            self.assertNotIn('changed', failed.stdout)
            self.assertEqual((dest / 'a.txt').read_text(), 'old\n')
            self.assertEqual([p.name for p in dest.parent.iterdir()], ['plugin'])

            # A new node has no plugin to compare with: it is still built.
            fresh = run(tarball, patch, tmp / 'new/plugin', env)
            self.assertEqual((fresh.returncode, fresh.stdout), (0, 'changed\n'), fresh.stderr)
            self.assertEqual((tmp / 'new/plugin/a.txt').read_text(), 'two\n')

    def test_unapplicable_patch_leaves_plugin_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # Inside a work tree git apply skips a git-format patch's paths without failing.
            subprocess.run(['git', 'init', '-q', str(tmp)], check=True)
            tarball = tmp / 'plugin.tar.gz'
            one_file_tarball(tarball)
            dest = tmp / 'src/plugin'
            dest.mkdir(parents=True)
            (dest / 'a.txt').write_text('old\n')
            bad, good = tmp / 'bad.patch', tmp / 'good.patch'
            bad.write_text('--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-zzz\n+two\n')
            good.write_text('diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+two\n')

            failed = run(tarball, bad, dest)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual((dest / 'a.txt').read_text(), 'old\n')
            self.assertEqual([p.name for p in dest.parent.iterdir()], ['plugin'])

            changed = run(tarball, good, dest)
            self.assertEqual((changed.returncode, changed.stdout), (0, 'changed\n'), changed.stderr)
            self.assertEqual((dest / 'a.txt').read_text(), 'two\n')

            same = run(tarball, good, dest)
            self.assertEqual((same.returncode, same.stdout), (0, ''), same.stderr)
            self.assertEqual([p.name for p in dest.parent.iterdir()], ['plugin'])

    def test_pinned_commit_takes_the_patch(self):
        # Renovate's plugin PRs change only the pin: this is their gate (it needs GitHub).
        group_vars = (ROOT / 'ansible/group_vars/edge.yml').read_text()
        commit = re.search(r'^edge_bouncer_plugin_commit: ([0-9a-f]{40})$', group_vars, re.M).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            tarball, dest = Path(tmp, 'plugin.tar.gz'), Path(tmp, 'src/plugin')
            with urllib.request.urlopen(URL.format(commit), timeout=60) as response:
                tarball.write_bytes(response.read())

            first = run(tarball, PATCH, dest)
            self.assertEqual((first.returncode, first.stdout), (0, 'changed\n'), first.stderr)
            again = run(tarball, PATCH, dest)  # an unchanged tree restarts nothing
            self.assertEqual((again.returncode, again.stdout), (0, ''), again.stderr)
            self.assertTrue((dest / 'bouncer_host_bypass_test.go').is_file())

            if shutil.which('go') is None:
                self.skipTest('go is not installed: the patch applies; its own Go test did not run')
            # Only the patch's own test: upstream's pkg/ip tests expect the fallback the patch removes.
            result = subprocess.run(['go', 'test', '-run', '^TestExcludedHost', '.'], cwd=dest, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
