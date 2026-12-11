import importlib.util
import io
import json
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'platform/hermes/web-relays.py'
PREFIX = 'http://172.31.248.1:'
VIDEO = {'id': 'hermes-video', 'label': 'Video (n7)', 'url': 'http://172.31.248.1:9121', 'token': 't' * 43}
ANHTHU = {'id': 'hermes-anhthu', 'label': 'Anh Thu (n3)', 'url': 'http://172.31.248.1:9122/', 'token': 'u' * 43}


def load():
    spec = importlib.util.spec_from_file_location('web_relays', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def saved(relay):
    """The row Hermes keeps for a saved relay (normalized URL, token envelope)."""
    return {'id': relay['id'], 'kind': 'remote', 'label': relay['label'], 'url': relay['url'].rstrip('/'),
            'authMode': 'token', 'token': {'encoding': 'plain', 'value': relay['token']}}


class FakeStore:
    """hermes_cli.gateway_connections as web-relays.py uses it."""

    def __init__(self, connections):
        self.connections = connections
        self.calls = []

    def read_registry(self):
        return {'version': 2, 'primary': 'local', 'connections': [dict(c) for c in self.connections]}

    def connection_secret(self, cid):
        row = next(c for c in self.connections if c['id'] == cid)
        return {'token': (row.get('token') or {}).get('value'), 'headers': {}}

    def remove_connection(self, cid):
        self.calls.append(('remove', cid))

    def save_connection(self, payload):
        self.calls.append(('save', payload))


class HermesWebRelays(unittest.TestCase):
    def setUp(self):
        self.mod = load()

    def plan(self, connections, relays, local_label='Coding (n6)'):
        store = FakeStore(connections)
        return self.mod.plan(store.read_registry(), lambda cid: store.connection_secret(cid)['token'],
                             lambda url: url.rstrip('/'), relays, PREFIX, local_label)

    def test_a_new_hub_saves_every_relay_and_names_itself(self):
        removals, saves = self.plan([{'id': 'local', 'kind': 'local', 'label': 'This device'}], [VIDEO, ANHTHU])
        self.assertEqual(removals, [])
        self.assertEqual(saves[0], {'id': 'local', 'kind': 'local', 'label': 'Coding (n6)'})
        self.assertEqual(saves[2], {'id': 'hermes-anhthu', 'kind': 'remote', 'label': 'Anh Thu (n3)',
                                    'url': 'http://172.31.248.1:9122', 'authMode': 'token', 'token': 'u' * 43})
        self.assertEqual([s['id'] for s in saves], ['local', 'hermes-video', 'hermes-anhthu'])

    def test_an_unchanged_store_needs_nothing(self):
        local = {'id': 'local', 'kind': 'local', 'label': 'Coding (n6)'}
        self.assertEqual(self.plan([local, saved(VIDEO), saved(ANHTHU)], [VIDEO, ANHTHU]), ([], []))

    def test_the_owners_name_for_the_hub_stays(self):
        local = {'id': 'local', 'kind': 'local', 'label': 'My hub'}
        self.assertEqual(self.plan([local, saved(VIDEO)], [VIDEO]), ([], []))

    def test_a_new_token_or_label_is_saved_again(self):
        local = {'id': 'local', 'kind': 'local', 'label': 'Coding (n6)'}
        _, saves = self.plan([local, saved(VIDEO)], [dict(VIDEO, token='n' * 43)])
        self.assertEqual([(s['id'], s['token']) for s in saves], [('hermes-video', 'n' * 43)])
        _, saves = self.plan([local, saved(VIDEO)], [dict(VIDEO, label='Video')])
        self.assertEqual([s['label'] for s in saves], ['Video'])

    def test_only_its_own_entries_of_agents_no_longer_relayed_go(self):
        local = {'id': 'local', 'kind': 'local', 'label': 'Coding (n6)'}
        owners = {'id': 'laptop', 'kind': 'remote', 'label': 'Laptop', 'url': 'https://laptop.example',
                  'authMode': 'token', 'token': {'encoding': 'plain', 'value': 'x'}}
        removals, saves = self.plan([local, saved(VIDEO), saved(ANHTHU), owners], [VIDEO])
        self.assertEqual((removals, saves), (['hermes-anhthu'], []))

    def run_main(self, request, connections):
        store = FakeStore(connections)
        package = types.ModuleType('hermes_cli')
        package.gateway_connections = store
        normalize = types.ModuleType('hermes_cli.gateway_connections_normalize')
        normalize.normalize_remote_base_url = lambda url: url.rstrip('/')
        modules = {'hermes_cli': package, 'hermes_cli.gateway_connections': store,
                   'hermes_cli.gateway_connections_normalize': normalize}
        out = io.StringIO()
        with mock.patch.dict(sys.modules, modules), mock.patch('sys.stdin', io.StringIO(json.dumps(request))), \
                redirect_stdout(out):
            self.mod.main()
        return store.calls, out.getvalue()

    def test_main_removes_first_then_saves_and_never_prints_a_token(self):
        connections = [{'id': 'local', 'kind': 'local', 'label': 'This device'}, saved(ANHTHU)]
        request = {'check': False, 'local_label': 'Coding (n6)', 'prefix': PREFIX, 'relays': [VIDEO]}
        calls, out = self.run_main(request, connections)
        self.assertEqual([c[0] for c in calls], ['remove', 'save', 'save'])
        self.assertEqual(calls[0], ('remove', 'hermes-anhthu'))
        self.assertEqual(out, 'changed hermes-anhthu local hermes-video\n')
        self.assertNotIn('t' * 10, out)

    def test_main_with_check_writes_nothing(self):
        connections = [{'id': 'local', 'kind': 'local', 'label': 'This device'}]
        request = {'check': True, 'local_label': 'Coding (n6)', 'prefix': PREFIX, 'relays': [VIDEO]}
        calls, out = self.run_main(request, connections)
        self.assertEqual(calls, [])
        self.assertEqual(out, 'changed local hermes-video\n')


if __name__ == '__main__':
    unittest.main()
