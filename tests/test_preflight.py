"""Preflight live Compose parity and installer command error boundaries."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
sys.path.insert(0, str(ROOT / 'install'))
import preflight
import installer
from core import Failure, app_registration, host_registration


class PreflightParity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name)
        self.runtime = self.config / 'runtime.env'
        self.runtime.write_text('TURNSTILE_SITE_KEY=fixture-only\nTURNSTILE_SECRET=x\nMEDIA_S3_ENDPOINT=https://s3.test\n'
                                'MEDIA_S3_BUCKET=b\nMEDIA_S3_ACCESS_KEY_ID=k\nMEDIA_S3_SECRET_ACCESS_KEY=s\n')
        self.registration = app_registration(ROOT, 'mc-hub-api')
        self.binding = host_registration(ROOT, 'n1-oci-sin1-arm-4c24g')['apps']['mc-hub-api']
        self.base = {
            'services': {name: {'container_name': name, 'environment': {'TURNSTILE_SITE_KEY': 'fixture-only'},
                               'networks': ['edge'], 'volumes': [{'type': 'volume', 'target': '/data', 'source': 'data'}]}
                         for name in ('mc-hub-api-blue', 'mc-hub-api-green')},
            'networks': {'edge': {'name': 'edge-mc-hub-api'}}, 'volumes': {'data': {'name': 'mc-hub-api-data'}},
        }
        self.live = {'State': {'Running': True}, 'Config': {'Env': ['TURNSTILE_SITE_KEY=fixture-only']},
                     'NetworkSettings': {'Networks': {'edge-mc-hub-api': {}}},
                     'Mounts': [{'Type': 'volume', 'Destination': '/data', 'Name': 'mc-hub-api-data'}]}

    def test_missing_runtime_env_fails(self):
        self.runtime.write_text('')
        with self.assertRaisesRegex(Failure, 'MISSING_RUNTIME_ENV'):
            preflight.check(ROOT, 'mc-hub-api', self.registration, self.binding, self.runtime, None)

    def test_compose_parity(self):
        with mock.patch('preflight.container', return_value=self.live), \
             mock.patch('preflight.container_digest', return_value='fixture@sha256:' + 'a' * 64), \
             mock.patch('preflight.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=json.dumps(self.base).encode())):
            composed = preflight.check(ROOT, 'mc-hub-api', self.registration, self.binding, self.runtime, None)
            self.assertEqual(set(composed['services']), {'mc-hub-api-blue', 'mc-hub-api-green'})


class InstallerCommandErrors(unittest.TestCase):
    def test_controller_error_survives_without_forwarding_secret_output(self):
        report = json.dumps({'status': 'failed', 'error_code': 'PUBLIC_HEALTH',
                             'detail': 'private credential'}).encode()
        result = SimpleNamespace(returncode=1, stdout=report, stderr=b'private credential')
        with mock.patch.object(installer.subprocess, 'run', return_value=result):
            with self.assertRaises(Failure) as caught:
                installer.run('/fixture/bin/deployctl', 'adopt', '--app', 'demo')
        self.assertEqual(caught.exception.code, 'PUBLIC_HEALTH')
        self.assertNotIn('private credential', str(caught.exception))

    def test_unstructured_or_foreign_command_output_stays_private(self):
        for command, output in (
                ('/fixture/bin/deployctl', b'private credential'),
                ('/fixture/bin/deployctl', b'[]'),
                ('/fixture/bin/deployctl', b'{"status":"failed","error_code":"private credential"}'),
                ('/bin/bash', b'{"status":"failed","error_code":"PUBLIC_HEALTH"}')):
            with self.subTest(command=command, output=output):
                result = SimpleNamespace(returncode=1, stdout=output, stderr=b'private credential')
                with mock.patch.object(installer.subprocess, 'run', return_value=result):
                    with self.assertRaises(Failure) as caught:
                        installer.run(command)
                self.assertEqual(caught.exception.code, 'COMMAND_FAILED')


class ReleaseLabels(unittest.TestCase):
    """Copies keep the source's SELinux label (admin_home_t from /root): systemd then cannot exec deployctl."""

    def install(self, reuse, restorecon=True):
        with tempfile.TemporaryDirectory() as name:
            base = Path(name)
            source, releases = base / 'source', base / 'releases'
            for area in installer.AREAS:
                (source / area).mkdir(parents=True)
            releases.mkdir()
            destination = releases / ('a' * 40)
            if reuse:
                destination.mkdir()
            with mock.patch.object(installer, 'RELEASES', releases), mock.patch.object(installer, 'tree', return_value={}), \
                    mock.patch.object(installer.os, 'chown'), mock.patch.object(installer, 'trusted_path') as trusted, \
                    mock.patch.object(installer.os.path, 'lexists', side_effect=lambda p: restorecon and str(p) == '/usr/sbin/restorecon'), \
                    mock.patch.object(installer, 'run') as run:
                installer.release_copy(source, destination, {})
            return run, trusted, destination

    def test_a_fresh_or_reused_release_is_relabeled(self):
        for reuse in (False, True):
            with self.subTest(reuse=reuse):
                run, trusted, destination = self.install(reuse)
                run.assert_called_once_with('/usr/sbin/restorecon', '-R', str(destination))
                trusted.assert_any_call(Path('/usr/sbin'), directory=True)

    def test_restorecon_symlink_to_setfiles_runs_by_its_own_name(self):
        # EL9/EL10: /usr/sbin/restorecon -> setfiles, which picks restorecon behaviour from argv[0].
        def strict(path, directory=False):
            if Path(path).is_symlink():
                raise Failure('UNTRUSTED_PATH')
            return path
        for link_uid in (0, 1000):
            with self.subTest(link_uid=link_uid), tempfile.TemporaryDirectory() as name:
                sbin = Path(name)
                (sbin / 'setfiles').write_text('')
                link = sbin / 'restorecon'
                link.symlink_to('setfiles')
                real_lstat = Path.lstat
                owner = lambda path: SimpleNamespace(st_uid=link_uid, st_mode=real_lstat(path).st_mode) if path == link else real_lstat(path)
                with mock.patch.object(installer, 'RESTORECON', link), mock.patch.object(installer, 'trusted_path', side_effect=strict) as trusted, \
                        mock.patch.object(Path, 'lstat', owner), mock.patch.object(installer, 'run') as run:
                    if link_uid:
                        with self.assertRaisesRegex(Failure, 'UNTRUSTED_PATH'):
                            installer.relabel(Path('/opt/vps-deploy/releases') / ('a' * 40))
                        run.assert_not_called()
                        continue
                    installer.relabel(Path('/opt/vps-deploy/releases') / ('a' * 40))
                run.assert_called_once_with(str(link), '-R', '/opt/vps-deploy/releases/' + 'a' * 40)
                trusted.assert_any_call(sbin, directory=True)
                trusted.assert_any_call((sbin / 'setfiles').resolve())

    def test_without_restorecon_nothing_runs(self):
        run, _, _ = self.install(False, restorecon=False)
        run.assert_not_called()


class InstallerBusy(unittest.TestCase):
    def busy(self, operation, status):
        with tempfile.TemporaryDirectory() as name:
            state = Path(name)
            (state / 'state.json').write_text(json.dumps({'operation': operation}))
            (state / 'requests/gh-1').mkdir(parents=True)
            (state / 'requests/gh-1/result.json').write_text(json.dumps({'status': status}))
            with mock.patch.object(installer, 'trusted_path'), \
                    mock.patch.object(installer, 'run', return_value=SimpleNamespace(stdout=b'')):
                installer.busy('demo', state)

    def test_a_receipt_a_later_reconcile_settled_does_not_block(self):
        self.busy(None, 'recovery_required')

    def test_a_pending_intent_or_running_request_blocks(self):
        for operation, status in (({'phase': 'prepared'}, 'complete'), (None, 'running'), (None, 'queued')):
            with self.subTest(operation=operation, status=status), self.assertRaisesRegex(Failure, 'INSTALL_BUSY'):
                self.busy(operation, status)


if __name__ == '__main__':
    unittest.main()
