import contextlib
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'lib'))
from core import Failure, atomic, json_bytes, load, save
import operations
loader = importlib.machinery.SourceFileLoader('deployctl_fixture', str(ROOT/'bin/deployctl'))
spec = importlib.util.spec_from_loader(loader.name, loader)
ctl = importlib.util.module_from_spec(spec)
loader.exec_module(ctl)

APP_IMAGE = 'ghcr.io/thedemontuan/mc-hub-api'
DIGEST = APP_IMAGE + '@sha256:' + 'd'*64
REQUEST = {'version':1, 'op':'deploy', 'app':'mc-hub-api', 'component':'app', 'request_id':'test-receipt', 'platform_ref':'a'*40, 'manifest_sha256':'b'*64, 'source_sha':'c'*40, 'image':DIGEST}
PROFILE = {'app': 'mc-hub-api', 'platform_ref': 'a'*40, 'registration': {'manifest': {'strategy': 'blue-green'}}, 'image_repository': APP_IMAGE}


class ReceiptRecovery(unittest.TestCase):
    def test_same_request_only_dispatches_once_and_conflict_rejected(self):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            state = home/'state'; state.mkdir(); (state/'requests').mkdir()
            locks = home/'locks'; locks.mkdir()
            fake_run = mock.Mock(return_value=mock.Mock(returncode=0))
            with mock.patch.object(ctl, 'load_profile', return_value=PROFILE), mock.patch.object(ctl, 'verify_request', return_value=home), mock.patch.object(ctl, 'trusted_path', side_effect=lambda p, **_: p), mock.patch.object(ctl, 'lock', side_effect=lambda *_: contextlib.nullcontext()), mock.patch.object(ctl.subprocess, 'run', fake_run), mock.patch.object(ctl, 'unit_active', return_value=True):
                first = ctl.submit(REQUEST, home, state, locks)
                second = ctl.submit(REQUEST, home, state, locks)
                self.assertEqual(first['request_id'], second['request_id'])
                self.assertEqual(len(list((state/'requests').iterdir())), 1)
                with self.assertRaisesRegex(Failure, 'REQUEST_CONFLICT'):
                    ctl.submit(dict(REQUEST, image=APP_IMAGE+'@sha256:'+'e'*64), home, state, locks)

    def test_prestart_retries_but_started_without_unit_never_replays(self):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            state = home/'state'; state.mkdir(); (state/'requests').mkdir()
            locks = home/'locks'; locks.mkdir()
            fake_run = mock.Mock(return_value=mock.Mock(returncode=0))
            with mock.patch.object(ctl, 'load_profile', return_value=PROFILE), mock.patch.object(ctl, 'verify_request', return_value=home), mock.patch.object(ctl, 'trusted_path', side_effect=lambda p, **_: p), mock.patch.object(ctl, 'lock', side_effect=lambda *_: contextlib.nullcontext()), mock.patch.object(ctl.subprocess, 'run', fake_run), mock.patch.object(ctl, 'unit_active', return_value=False):
                ctl.submit(REQUEST, home, state, locks)
                ctl.submit(REQUEST, home, state, locks)
                atomic(state/'requests'/REQUEST['request_id']/'started', b'1')
                self.assertEqual(ctl.submit(REQUEST, home, state, locks)['status'], 'recovery_required')
                self.assertEqual(load(state/'requests'/REQUEST['request_id']/'request.json'), REQUEST)

    def test_route_ack_crash_commits_recorded_target(self):
        with tempfile.TemporaryDirectory() as home:
            home=Path(home); (home/'requests').mkdir()
            old_ref=DIGEST; new_ref=APP_IMAGE+'@sha256:'+'e'*64
            old={'slot':'blue','image':old_ref,'platform_ref':'a'*40,'manifest_sha256':'b'*64}
            new=dict(old,slot='green',image=new_ref)
            original=b'old route bytes'; candidate=b'new route bytes'
            snapshot=home/'requests'/'snapshot'; atomic(snapshot,original)
            intent={'request_id':'crashed','component':'app','phase':'publishing','old_hash':__import__('core').digest(original),'old_generation':'1'*32,'snapshot':str(snapshot),'target':'green','image':new_ref,'new_hash':__import__('core').digest(candidate),'new_generation':'2'*32,'target_entry':new}
            state={'version':1,'revision':4,'active':old,'previous':None,'operation':intent,'generation':'1'*32,'draining':None}
            save(home/'state.json',state)
            with mock.patch.object(operations,'lock',side_effect=lambda *_: contextlib.nullcontext()), mock.patch.object(operations.route,'dynamic',return_value=home), mock.patch.object(operations.route,'preflight',return_value=(home/'route.yml',candidate,{})), mock.patch.object(operations.route,'route_state',return_value=('green','2'*32)), mock.patch.object(operations,'wait_health') as direct, mock.patch.object(operations.route,'ack') as ack:
                profile = {'app': 'mc-hub-api', 'route_name': 'mc-hub-api.yml'}
                operations.reconcile({'component':'app'},state,home,home,home,profile,home)
                self.assertEqual(state['active']['image'], new_ref)
            observed=load(home/'state.json')
            self.assertEqual(observed['active'],new)
            self.assertEqual(observed['previous'],old)
            self.assertEqual(observed['draining'],'blue')
            self.assertIsNone(observed['operation'])

    def test_writer_snapshot_requires_a_fresh_matching_lease(self):
        profile = dict(PROFILE, host_registration={'host': 'n1-test', 'edge': {'id': 'n1'}}, registration={'host': 'n1-test'})
        with tempfile.TemporaryDirectory() as home, mock.patch.object(operations, 'docker') as docker:
            lease = Path(home) / 'lease'
            with mock.patch.object(operations, 'trusted_path', return_value=lease):
                replica = dict(profile, host_registration={'host': 'n2-test', 'edge': {'id': 'n2'}})
                save(lease, {'writer': 'n2', 'epoch': 5})
                for node in (profile, replica):
                    with self.assertRaisesRegex(Failure, 'WRITER_MISMATCH'):
                        operations.backup_writer(node, {'slot': 'blue'}, 'deploy')
                save(lease, {'writer': 'n1', 'epoch': 4})
                with mock.patch.object(operations.time, 'time', return_value=lease.stat().st_mtime + 121):
                    with self.assertRaisesRegex(Failure, 'WRITER_MISMATCH'):
                        operations.backup_writer(profile, {'slot': 'blue'}, 'deploy')
                docker.assert_not_called()
                operations.backup_writer(profile, {'slot': 'blue'}, 'deploy')
                self.assertEqual(docker.call_args.args[1], 'mc-hub-api-blue')
                self.assertEqual(docker.call_args.args[-2:], ('pre-release-deploy.db', '4'))
                operations.backup_writer(replica, {'slot': 'green'}, 'deploy')
                self.assertEqual(docker.call_args.args[-2:], ('replica', '4'))
                self.assertNotIn('backup', docker.call_args.args[4])

    def test_rollback_must_belong_to_the_active_deploy(self):
        active = operations.entry('blue', DIGEST, REQUEST)
        self.assertEqual(active['source_sha'], REQUEST['source_sha'])
        state = dict(active=active, previous=None, operation=None)
        req = dict(REQUEST, op='rollback', request_id='gh-other-app-rollback')
        with self.assertRaisesRegex(Failure, 'ROLLBACK_CONFLICT'):
            operations.transaction(req, state, None, None, None, PROFILE, None)
        with self.assertRaisesRegex(Failure, 'DRAIN_UNSAFE'):
            operations.cleanup(dict(state, draining='blue'), None, PROFILE)

    def test_old_route_recovery_drains_only_a_started_candidate(self):
        with tempfile.TemporaryDirectory() as home, contextlib.ExitStack() as stack:
            home = Path(home)
            atomic(home/'snapshot', b'old')
            stack.enter_context(mock.patch.object(operations, 'lock', return_value=contextlib.nullcontext()))
            stack.enter_context(mock.patch.object(operations.route, 'dynamic', return_value=home))
            stack.enter_context(mock.patch.object(operations.route, 'preflight', return_value=(home/'route', b'old', {})))
            stack.enter_context(mock.patch.object(operations.route, 'ack'))
            stack.enter_context(mock.patch.object(operations, 'health'))
            stack.enter_context(mock.patch.object(operations, 'container', side_effect=Failure('CONTAINER_STOPPED')))
            for phase, draining in [('prepared', None), ('candidate_ready', 'green'), ('publishing', 'green')]:
                intent = dict(component='app', phase=phase, target='green', image=DIGEST, old_generation='old',
                              old_hash=operations.digest(b'old'), snapshot=str(home/'snapshot'))
                state = dict(operation=intent, active=dict(slot='blue', image=DIGEST), revision=1, draining=None)
                operations.reconcile({}, state, home, home, home, PROFILE, home)
                self.assertEqual(load(home/'state.json')['draining'], draining)
                self.assertIsNone(state['operation'])

    def test_unproven_candidate_preserves_old_and_requires_recovery(self):
        with tempfile.TemporaryDirectory() as home:
            home=Path(home); original=b'old'; candidate=b'new'
            atomic(home/'snapshot',original)
            old={'slot':'blue','image':DIGEST,'platform_ref':'a'*40,'manifest_sha256':'b'*64}
            new=dict(old,slot='green')
            state={'version':1,'revision':2,'active':old,'previous':None,'operation':{'request_id':'crashed','component':'app','phase':'publishing','old_hash':__import__('core').digest(original),'old_generation':'1'*32,'snapshot':str(home/'snapshot'),'target':'green','image':DIGEST,'new_hash':__import__('core').digest(candidate),'new_generation':'2'*32,'target_entry':new},'generation':'1'*32,'draining':None}
            save(home/'state.json',state)
            with mock.patch.object(operations,'lock',side_effect=lambda *_: contextlib.nullcontext()), mock.patch.object(operations.route,'dynamic',return_value=home), mock.patch.object(operations.route,'preflight',return_value=(home/'route.yml',candidate,{})), mock.patch.object(operations.route,'route_state',return_value=('green','2'*32)), mock.patch.object(operations,'wait_health',side_effect=Failure('CANDIDATE_UNHEALTHY')), mock.patch.object(operations.route,'ack') as ack:
                with self.assertRaisesRegex(Failure,'RECOVERY_REQUIRED'):
                    operations.reconcile({'component':'app'},state,home,home,home,{'app': 'mc-hub-api', 'route_name': 'mc-hub-api.yml'},home)
                ack.assert_not_called()
            observed=load(home/'state.json')
            self.assertEqual(observed['active'],old)
            self.assertEqual(observed['operation']['phase'],'recovery_required')



if __name__ == '__main__':
    unittest.main()
