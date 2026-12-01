import copy
import re
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edge_lb  # noqa: E402
from tunnel_api import Failure, permission  # noqa: E402

ALL = ('edge-lb', 'edge-lb-cpa', 'edge-lb-live')


class Cloudflare:
    """Just enough of the Cloudflare API for edge_lb, with every write in `events`.

    scripts: name -> {'deployments': [[(version, percentage), ...], ...] newest first,
    'versions': [{'id', 'source', 'digest'}, ...] newest first, 'migration_tag', 'secrets', 'schedules'}.
    /settings describe the newest version, as the API does not say which one it describes."""
    account = '0' * 32
    token = 't'

    def __init__(self, scripts=None, routes=None, queue=True, consumer=True):
        self.scripts = scripts or {}
        self.routes = dict(routes or {})
        self.queue, self.consumer = queue, consumer
        self.events, self.uploads = [], 0

    def script(self, name, version, digest=None, source='api', migration_tag=None, secrets=(), schedules=()):
        self.scripts[name] = {'deployments': [[(version, 100)]], 'versions': [{'id': version, 'source': source, 'digest': digest}],
                              'migration_tag': migration_tag, 'secrets': set(secrets), 'schedules': list(schedules)}

    def send_worker(self, client, method, path, metadata, files):
        name = path.split('/workers/scripts/')[1].split('/')[0]
        self.uploads += 1
        text = next((b['text'] for b in metadata['bindings'] if b.get('name') == edge_lb.DIGEST), None)
        version = {'id': name + '-' + str(self.uploads), 'source': 'api', 'digest': text}
        script = self.scripts.setdefault(name, {'deployments': [], 'versions': [], 'migration_tag': None, 'secrets': set(), 'schedules': []})
        script['versions'].insert(0, version)
        if method == 'PUT':
            script['deployments'].insert(0, [(version['id'], 100)])
            script['migration_tag'] = metadata.get('migrations', {}).get('new_tag', script['migration_tag'])
        self.events.append(('put' if method == 'PUT' else 'version', name))
        return {'id': version['id']}

    def get(self, path):
        return self.request('GET', path)

    def request(self, method, path, body=None):
        return self._response(method, path, body)[0]['result']

    def _response(self, method, path, body):
        path, _, _ = path.partition('?')
        if method != 'GET':
            self.events.append((method, path, copy.deepcopy(body)))
        if path == '/zones':
            value = [{'name': 'thedemontuan.dev', 'id': 'z', 'account': {'id': self.account}}]
        elif path == '/zones/z/workers/routes':
            if method == 'POST':
                self.routes[body['pattern']] = body['script']
            value = [{'id': 'r-' + pattern.replace('/', '|'), 'pattern': pattern, 'script': script, 'request_limit_fail_open': True}
                     for pattern, script in self.routes.items()]
        elif path.startswith('/zones/z/workers/routes/'):
            pattern = path[len('/zones/z/workers/routes/r-'):].replace('|', '/')
            if method == 'PUT':
                self.routes[pattern] = body['script']
            elif method == 'DELETE':
                del self.routes[pattern]
            value = {}
        elif path.endswith('/queues'):
            value = [{'queue_name': edge_lb.QUEUE, 'queue_id': 'q'}] if self.queue else []
        elif path.endswith('/consumers'):
            value = [{'script': 'edge-lb'}] if self.consumer else []
        elif path.endswith('/workers/scripts'):
            value = [{'id': name, 'migration_tag': script['migration_tag']} for name, script in self.scripts.items()]
        else:
            name, _, rest = path.split('/workers/scripts/')[1].partition('/')
            script = self.scripts[name]
            if rest == 'deployments' and method == 'POST':
                script['deployments'].insert(0, [(v['version_id'], v['percentage']) for v in body['versions']])
                value = {}
            elif rest == 'deployments':
                value = {'deployments': [{'versions': [{'version_id': v, 'percentage': p} for v, p in d]} for d in script['deployments']]}
            elif rest == 'versions':
                value = {'items': [{'id': v['id'], 'metadata': {'source': v['source']}} for v in script['versions']]}
            elif rest == 'settings':
                newest = script['versions'][0]
                value = {'bindings': [{'type': 'plain_text', 'name': edge_lb.DIGEST, 'text': newest['digest']}] if newest['digest'] else []}
            elif rest == 'secrets':
                value = [{'name': name} for name in sorted(script['secrets'])]
            elif rest == 'schedules':
                if method == 'PUT':
                    script['schedules'] = [s['cron'] for s in body]
                value = {'schedules': [{'cron': cron} for cron in script['schedules']]}
            else:
                raise AssertionError('unexpected ' + method + ' ' + path)
        return {'result': value}, 0


def digests(edge, worker_dir=None, live_zones=('z1',)):
    """Each Worker's digest with its migrations done, as apply computes it once they are."""
    tags = {'edge-lb': 'v2', 'edge-lb-live': 'v1', 'edge-lb-cpa': None}
    return {s: edge_lb.digest(edge_lb.bindings(edge, tags[s], live_zones, s), edge_lb.parts(edge, s, worker_dir or edge_lb.WORKER)) for s in ALL}


class EdgeLb(unittest.TestCase):
    def test_committed_worker_config_matches_the_registry(self):
        # Weights, nodes and rules live in hosts/ and registry/; config.mjs is only their rendering.
        self.assertEqual((edge_lb.WORKER / 'config.mjs').read_text(), edge_lb.rendered())

    def test_a_replica_host_without_an_edge_identity_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('hosts', 'registry'):
                shutil.copytree(edge_lb.ROOT / name, root / name)
            path = root / 'hosts/n2-oci-sin2-arm-4c24g.yml'
            text = path.read_text()
            start = text.index('edge:\n')
            path.write_text(text[:start] + text[text.index('apps:\n'):])
            with self.assertRaisesRegex(Failure, 'EDGE_NODE_REQUIRED'):
                edge_lb.plan(root)

    def test_each_durable_object_class_migrates_once_and_secrets_survive_uploads(self):
        edge = edge_lb.plan()
        first = edge_lb.bindings(edge, None)
        self.assertEqual(first['migrations'], {'new_tag': 'v2', 'steps': [{'new_sqlite_classes': ['Lease']}, {'new_sqlite_classes': ['Live']}]})
        self.assertEqual(first['keep_bindings'], ['secret_text'])
        self.assertIn({'type': 'queue', 'name': 'WRITES', 'queue_name': 'edge-lb-writes'}, first['bindings'])
        self.assertIn(edge_lb.WRITE_LIMIT, first['bindings'])
        # The deployed Worker has Lease (v1): only Live is created, nothing is recreated.
        self.assertEqual(edge_lb.bindings(edge, 'v1')['migrations'], {'new_tag': 'v2', 'old_tag': 'v1', 'steps': [{'new_sqlite_classes': ['Live']}]})
        self.assertNotIn('migrations', edge_lb.bindings(edge, 'v2'))

    def test_narrower_routes_on_a_balanced_host_are_removed_but_not_other_workers(self):
        class Routes:
            def get(self, path):
                return [{'id': 'a', 'pattern': 'thedemontuan.dev/*', 'script': 'edge-lb', 'request_limit_fail_open': True},
                        {'id': 'b', 'pattern': 'thedemontuan.dev/_astro/*', 'script': None},
                        {'id': 'c', 'pattern': 'other.thedemontuan.dev/*', 'script': None}]
        changes = edge_lb.route_changes(Routes(), {'z': 'zone'}, {'z': {'thedemontuan.dev/*': 'edge-lb'}})
        self.assertEqual(changes, [('DELETE', '/zones/zone/workers/routes/b', {'pattern': 'thedemontuan.dev/_astro/*'})])
        class Foreign(Routes):
            def get(self, path):
                return super().get(path) + [{'id': 'd', 'pattern': 'thedemontuan.dev/x/*', 'script': 'someone-else'}]
        self.assertEqual(len(edge_lb.route_changes(Foreign(), {'z': 'zone'}, {'z': {'thedemontuan.dev/*': 'edge-lb'}})), 1)

    def test_each_worker_gets_only_its_own_hosts_and_inputs(self):
        worker = edge_lb.plan()['worker']
        lb, cpa, live = (edge_lb.worker_config(worker, s) for s in ALL)
        self.assertEqual(set(lb['sites']), {'thedemontuan.dev', 'api.thedemontuan.dev'})
        self.assertEqual(set(cpa['sites']), {'cpa.thedemontuan.dev', 'cpa-api.thedemontuan.dev'})
        self.assertEqual(set(cpa['rules']), {'cliproxyapi'})
        self.assertNotIn('cliproxyapi', lb['rules'])
        # edge-lb answers only live.<zone>/ingest/* there: the host, and every node's address (feed.mjs).
        self.assertEqual(lb['live'], {'host': 'live.thedemontuan.dev'})
        self.assertEqual(set(lb['nodes']), set(worker['nodes']))
        self.assertEqual(live['live'], edge_lb.LIVE)
        self.assertNotIn('sites', live)
        self.assertNotIn('live', cpa)
        self.assertTrue(all(set(node) <= {'ip', 'name', 'location'} for node in live['nodes'].values()))

    def test_routes_send_each_host_to_its_worker_and_ingest_to_edge_lb(self):
        routes = edge_lb.routes(edge_lb.plan())['thedemontuan.dev']
        self.assertEqual(routes, {'thedemontuan.dev/*': 'edge-lb', 'api.thedemontuan.dev/*': 'edge-lb',
                                  'cpa.thedemontuan.dev/*': 'edge-lb-cpa', 'cpa-api.thedemontuan.dev/*': 'edge-lb-cpa',
                                  'live.thedemontuan.dev/*': 'edge-lb-live', 'live.thedemontuan.dev/ingest/*': 'edge-lb'})

    def test_bindings_per_worker(self):
        edge = edge_lb.plan()
        cpa = edge_lb.bindings(edge, None, (), 'edge-lb-cpa')
        self.assertEqual((cpa['main_module'], cpa['bindings']), ('cpa.mjs', [edge_lb.METRICS, edge_lb.VERSION]))
        self.assertNotIn('migrations', cpa)
        live = edge_lb.bindings(edge, None, ['z1'], 'edge-lb-live')
        self.assertEqual(live['main_module'], 'live.mjs')
        self.assertEqual(live['migrations'], {'new_tag': 'v1', 'steps': [{'new_sqlite_classes': ['Live']}]})
        self.assertNotIn('migrations', edge_lb.bindings(edge, 'v1', ['z1'], 'edge-lb-live'))
        self.assertEqual(live['bindings'], [{'type': 'durable_object_namespace', 'name': 'LIVE', 'class_name': 'Live'},
                                            {'type': 'plain_text', 'name': 'LIVE_ZONES', 'text': '["z1"]'}, edge_lb.VERSION])
        lb = edge_lb.bindings(edge, 'v2')
        self.assertIn({'type': 'durable_object_namespace', 'name': 'LIVE', 'class_name': 'Live', 'script_name': 'edge-lb-live'}, lb['bindings'])
        self.assertFalse(any(b['name'] == 'LIVE_ZONES' for b in lb['bindings']))
        self.assertEqual(lb['bindings'][-1], edge_lb.VERSION)
        self.assertNotIn('migrations', lb)

    def test_every_relative_import_is_uploaded_with_its_worker(self):
        for script, files in edge_lb.WORKERS.items():
            for name in files:
                if name.endswith('.mjs'):
                    imported = set(re.findall(r'^(?:import|export)\b[^;]*?from "\./([^"]+)"', (edge_lb.WORKER / name).read_text(), re.M))
                    self.assertLessEqual(imported, set(files) | {'config.mjs'}, script + ':' + name)

    def test_a_change_for_one_worker_leaves_the_others_digest_alone(self):
        edge = edge_lb.plan()
        with tempfile.TemporaryDirectory() as directory:
            worker_dir = Path(directory) / 'edge-lb'
            shutil.copytree(edge_lb.WORKER, worker_dir)
            base = digests(edge, worker_dir)

            def changed(after):
                return {s for s in ALL if after[s] != base[s]}

            for name, expected in (('cpa.mjs', {'edge-lb-cpa'}), ('live.mjs', {'edge-lb-live'}), ('live.html', {'edge-lb-live'}),
                                   ('index.mjs', {'edge-lb'}), ('feed.mjs', {'edge-lb'}), ('balance.mjs', {'edge-lb', 'edge-lb-cpa'}),
                                   ('clean.mjs', {'edge-lb', 'edge-lb-live'}), ('version.mjs', set(ALL))):
                path = worker_dir / name
                text = path.read_text()
                path.write_text(text + '\n')
                self.assertEqual(changed(digests(edge, worker_dir)), expected, name)
                path.write_text(text)
            for edit, expected in ((lambda e: e['worker']['rules']['cliproxyapi'].update(x=1), {'edge-lb-cpa'}),
                                   (lambda e: e['worker']['rules']['mc-hub'].update(sticky_seconds=99), {'edge-lb'}),
                                   (lambda e: e['worker']['nodes']['n3'].update(weight=1), {'edge-lb', 'edge-lb-cpa'})):
                edited = copy.deepcopy(edge)
                edit(edited)
                self.assertEqual(changed(digests(edited, worker_dir)), expected)
            self.assertEqual(changed(digests(edge, worker_dir, ('z1', 'z2'))), {'edge-lb-live'})

    def test_the_digest_ignores_migrations_only(self):
        edge = edge_lb.plan()
        parts = edge_lb.parts(edge, 'edge-lb')
        self.assertEqual(edge_lb.digest(edge_lb.bindings(edge, None), parts), edge_lb.digest(edge_lb.bindings(edge, 'v2'), parts))
        self.assertRegex(edge_lb.digest(edge_lb.bindings(edge, 'v2'), parts), r'^[0-9a-f]{64}$')

    def test_smoke_checks_only_what_their_worker_serves(self):
        patterns = edge_lb.routes(edge_lb.plan())['thedemontuan.dev']
        for script, checks in edge_lb.SMOKE.items():
            for _, url, _ in checks:
                parts = urllib.parse.urlsplit(url)
                # The most specific pattern wins (Cloudflare routes).
                owner = max((p for p in patterns if (parts.hostname + parts.path).startswith(p[:-1])), key=len)
                self.assertEqual(patterns[owner], script, url)

    def patch(self, name, value):
        original = getattr(edge_lb, name)
        setattr(edge_lb, name, value)
        self.addCleanup(setattr, edge_lb, name, original)

    def smokes(self, cf, failing=()):
        def smoke(script, version):
            cf.events.append(('smoke', script, version))
            if script in failing:
                raise Failure('EDGE_SMOKE_FAILED:' + script)
        self.patch('smoke', smoke)

    def deployments(self, cf):
        return [event[2]['versions'] for event in cf.events if event[0] == 'POST' and event[1].endswith('/deployments')]

    def test_deployed_trusts_the_digest_only_for_the_single_latest_api_version(self):
        cf = Cloudflare()
        cf.script('edge-lb', 'v1', digest='d')
        self.assertEqual(edge_lb.deployed(cf, 'edge-lb'), {'version': 'v1', 'latest': 'v1', 'digest': 'd', 'source': 'api', 'split': False})
        # A newer version that never took traffic (its smoke failed): /settings may describe it, so no digest.
        cf.scripts['edge-lb']['versions'].insert(0, {'id': 'v2', 'source': 'api', 'digest': 'd2'})
        self.assertEqual(edge_lb.deployed(cf, 'edge-lb')['digest'], None)
        cf.scripts['edge-lb']['deployments'].insert(0, [('v1', 100), ('v2', 0)])
        self.assertEqual((edge_lb.deployed(cf, 'edge-lb')['version'], edge_lb.deployed(cf, 'edge-lb')['split']), ('v1', True))
        cf.script('edge-lb', 'v3', digest='d', source='dash')
        self.assertEqual(edge_lb.deployed(cf, 'edge-lb')['source'], 'dash')

    def test_a_routed_version_is_smoke_tested_at_0_percent_then_promoted(self):
        cf = Cloudflare()
        cf.script('edge-lb', 'v1', digest='old')
        self.patch('send_worker', cf.send_worker)
        self.smokes(cf)
        delivered = edge_lb.deliver(cf, 'edge-lb', {'bindings': []}, [], edge_lb.deployed(cf, 'edge-lb'), routed=True)
        self.assertEqual(delivered, {'version': 'edge-lb-1', 'previous': 'v1', 'via': 'versions'})
        self.assertEqual(self.deployments(cf), [[{'version_id': 'v1', 'percentage': 100}, {'version_id': 'edge-lb-1', 'percentage': edge_lb.SMOKE_PERCENT}],
                                                [{'version_id': 'edge-lb-1', 'percentage': 100}]])
        self.assertIn(('smoke', 'edge-lb', 'edge-lb-1'), cf.events)

    def test_a_failed_smoke_never_gives_the_new_version_traffic(self):
        cf = Cloudflare()
        cf.script('edge-lb', 'v1', digest='old')
        self.patch('send_worker', cf.send_worker)
        self.smokes(cf, failing={'edge-lb'})
        with self.assertRaisesRegex(Failure, 'EDGE_SMOKE_FAILED:edge-lb'):
            edge_lb.deliver(cf, 'edge-lb', {'bindings': []}, [], edge_lb.deployed(cf, 'edge-lb'), routed=True)
        self.assertEqual(self.deployments(cf)[-1], [{'version_id': 'v1', 'percentage': 100}])
        self.assertNotIn([{'version_id': 'edge-lb-1', 'percentage': 100}], self.deployments(cf))

    def test_new_workers_and_migrations_go_through_put(self):
        cf = Cloudflare()
        self.patch('send_worker', cf.send_worker)
        self.smokes(cf)
        self.assertEqual(edge_lb.deliver(cf, 'edge-lb-live', {'bindings': []}, [], None, routed=False)['via'], 'put')
        state = edge_lb.deployed(cf, 'edge-lb-live')
        migrating = {'bindings': [], 'migrations': {'new_tag': 'v2', 'old_tag': 'v1', 'steps': []}}
        self.assertEqual(edge_lb.deliver(cf, 'edge-lb-live', migrating, [], state, routed=True),
                         {'version': 'edge-lb-live-2', 'previous': 'edge-lb-live-1', 'via': 'put'})
        self.assertEqual([e for e in cf.events if e[0] in ('put', 'version', 'smoke')],
                         [('put', 'edge-lb-live'), ('put', 'edge-lb-live'), ('smoke', 'edge-lb-live', 'edge-lb-live-2')])

    def test_an_unrouted_worker_is_deployed_without_a_smoke(self):
        cf = Cloudflare()
        cf.script('edge-lb-live', 'v1', source='wrangler')
        self.patch('send_worker', cf.send_worker)
        self.smokes(cf)
        edge_lb.deliver(cf, 'edge-lb-live', {'bindings': []}, [], edge_lb.deployed(cf, 'edge-lb-live'), routed=False)
        self.assertEqual(self.deployments(cf), [[{'version_id': 'edge-lb-live-1', 'percentage': 100}]])
        self.assertFalse(any(e[0] == 'smoke' for e in cf.events))

    def test_smoke_waits_for_the_new_version_then_checks_the_status(self):
        answers, asked = [(200, 'v1'), (200, 'v2'), (200, 'v2'), (200, 'v2'), (403, 'v2')], []
        self.patch('probe', lambda method, url, headers: asked.append((method, url, dict(headers))) or answers.pop(0))
        self.patch('SMOKE_SECONDS', 5)
        sleep = edge_lb.time.sleep
        edge_lb.time.sleep = lambda seconds: None
        self.addCleanup(setattr, edge_lb.time, 'sleep', sleep)
        edge_lb.smoke('edge-lb', 'v2')
        self.assertEqual([url for _, url, _ in asked], ['https://thedemontuan.dev/'] * 2 + [url for _, url, _ in edge_lb.SMOKE['edge-lb'][1:]])
        self.assertEqual(asked[0][2]['Cloudflare-Workers-Version-Overrides'], 'edge-lb="v2"')
        self.assertEqual(asked[0][2]['X-Edge-Smoke'], '1')
        # A version older than this tool stamps nothing: its status alone is checked.
        answers[:] = [(401, None)]
        edge_lb.smoke('edge-lb-cpa', None)
        self.patch('SMOKE_SECONDS', 0)
        answers[:] = [(500, 'v2')]
        with self.assertRaisesRegex(Failure, r'EDGE_SMOKE_FAILED:edge-lb-cpa:GET https://cpa-api.thedemontuan.dev/v1/models: HTTP 500'):
            edge_lb.smoke('edge-lb-cpa', 'v2')

    def test_permission_names_the_worker_route_and_queue_scopes(self):
        self.assertEqual(permission('/accounts/a/workers/scripts/edge-lb/versions', 'POST'), 'Workers Scripts: Edit')
        self.assertEqual(permission('/accounts/a/workers/scripts', 'GET'), 'Workers Scripts: Read')
        self.assertEqual(permission('/zones/z/workers/routes', 'GET'), 'Workers Routes: Read')
        self.assertEqual(permission('/zones/z/workers/routes/r', 'PUT'), 'Workers Routes: Edit')
        self.assertEqual(permission('/accounts/a/queues', 'POST'), 'Queues: Edit')


if __name__ == '__main__':
    unittest.main()
