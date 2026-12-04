import contextlib
import copy
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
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

    def script(self, name, version, digest=None, source='api', migration_tag=None, secrets=(), schedules=(), names=()):
        self.scripts[name] = {'deployments': [[(version, 100)]], 'versions': [{'id': version, 'source': source, 'digest': digest, 'names': list(names)}],
                              'migration_tag': migration_tag, 'secrets': set(secrets), 'schedules': list(schedules)}

    def send_worker(self, client, method, path, metadata, files):
        name = path.split('/workers/scripts/')[1].split('/')[0]
        self.uploads += 1
        text = next((b['text'] for b in metadata['bindings'] if b.get('name') == edge_lb.DIGEST), None)
        version = {'id': name + '-' + str(self.uploads), 'source': 'api', 'digest': text, 'names': [b['name'] for b in metadata['bindings']]}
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
            elif rest.startswith('versions/'):
                version = next(v for v in script['versions'] if v['id'] == rest[len('versions/'):])
                value = {'id': version['id'], 'resources': {'bindings': [{'name': n} for n in version['names']]}}
            elif rest == 'settings':
                newest = script['versions'][0]
                value = {'bindings': [{'type': 'plain_text', 'name': edge_lb.DIGEST, 'text': newest['digest']}] if newest['digest'] else []}
            elif rest == 'secrets':
                value = [{'name': name} for name in sorted(script['secrets'])]
            elif rest == 'schedules':
                if method == 'PUT':
                    script['schedules'] = [s['cron'] for s in body]
                value = {'schedules': [{'cron': cron} for cron in script['schedules']]}
            elif rest == 'script-settings':
                if method == 'PATCH':
                    script.setdefault('settings', {}).update(body)
                value = script.get('settings', {})
            else:
                raise AssertionError('unexpected ' + method + ' ' + path)
        return {'result': value}, 0


TAGS = {'edge-lb': 'v2', 'edge-lb-live': 'v1', 'edge-lb-cpa': None}
# edge-lb's Workers Logs: our own log lines only (invocation logs may carry request headers); only
# the required fields, so drift never hangs on a default Cloudflare may not echo.
WORKERS_LOGS = {'enabled': True, 'logs': {'enabled': True, 'invocation_logs': False}}
# Binding names of edge-lb's version from before the split (one Worker for every host).
MONOLITH = ['MEDIA', 'METRICS', 'WRITE_LIMIT', 'LIVE', 'LIVE_ZONES', 'LEASE', 'WRITES']


def settled():
    """Cloudflare after the rollout: every Worker serving what this checkout uploads, routes in place."""
    edge = edge_lb.plan()
    cf = Cloudflare(routes=edge_lb.routes(edge)['thedemontuan.dev'])
    for script, tag in TAGS.items():
        metadata = edge_lb.bindings(edge, tag, ['z'], script)
        cf.script(script, script + '-v0', digest=edge_lb.digest(metadata, edge_lb.parts(edge, script)), migration_tag=tag,
                  secrets=edge_lb.SECRETS[script], schedules=[] if script == 'edge-lb-cpa' else [edge_lb.CRON],
                  names=[b['name'] for b in metadata['bindings']] + [edge_lb.DIGEST])
    # Cloudflare answers with more than apply sets.
    cf.scripts['edge-lb']['settings'] = {'logpush': False, 'observability': dict(WORKERS_LOGS, head_sampling_rate=1, logs=dict(WORKERS_LOGS['logs'], persist=True))}
    return cf


def before_rollout():
    """Cloudflare today: one edge-lb (uploaded before digests existed) on every host."""
    edge = edge_lb.plan()
    cf = Cloudflare(routes={host + '/*': 'edge-lb' for host in [*edge['worker']['sites'], edge_lb.LIVE['host']]})
    cf.script('edge-lb', 'old', migration_tag='v2', secrets=edge_lb.SECRETS['edge-lb'], schedules=[edge_lb.CRON], names=MONOLITH)
    return cf


def trace(cf):
    """Each write, shortly: uploads, deployments (percentages), routes, schedules, smokes."""
    out = []
    for event in cf.events:
        if event[0] in ('put', 'version', 'smoke'):
            out.append(event[0] + ' ' + event[1])
            continue
        method, path, body = event
        script = path.split('/workers/scripts/')[1].split('/')[0] if '/workers/scripts/' in path else ''
        if '/workers/routes' in path:
            out.append(method + ' ' + (body['pattern'] + ' ' + body['script'] if body else path.rsplit('/', 1)[1]))
        elif path.endswith('/deployments'):
            out.append('deploy ' + script + ' ' + ','.join(str(v['percentage']) for v in body['versions']))
        elif path.endswith('/schedules'):
            out.append('schedules ' + script + ' ' + ','.join(s['cron'] for s in body))
        elif path.endswith('/script-settings'):
            out.append('settings ' + script)
        else:
            out.append(method + ' ' + path)
    return out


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
        changes, moved = edge_lb.route_changes(Routes(), {'z': 'zone'}, {'z': {'thedemontuan.dev/*': 'edge-lb'}})
        self.assertEqual(changes, [('DELETE', '/zones/zone/workers/routes/b', {'pattern': 'thedemontuan.dev/_astro/*'}, None)])
        self.assertEqual(moved, set())
        class Foreign(Routes):
            def get(self, path):
                return super().get(path) + [{'id': 'd', 'pattern': 'thedemontuan.dev/x/*', 'script': 'someone-else'}]
        self.assertEqual(len(edge_lb.route_changes(Foreign(), {'z': 'zone'}, {'z': {'thedemontuan.dev/*': 'edge-lb'}})[0]), 1)

    def test_route_changes_name_the_worker_giving_up_a_route_and_go_most_specific_first(self):
        cf = Cloudflare(routes={'cpa.thedemontuan.dev/*': 'edge-lb', 'live.thedemontuan.dev/*': 'edge-lb', 'x.thedemontuan.dev/*': 'edge-lb-cpa'})
        changes, moved = edge_lb.route_changes(cf, {'thedemontuan.dev': 'z'}, {'thedemontuan.dev': {
            'cpa.thedemontuan.dev/*': 'edge-lb-cpa', 'live.thedemontuan.dev/*': 'edge-lb-live', 'live.thedemontuan.dev/ingest/*': 'edge-lb',
            'x.thedemontuan.dev/*': 'edge-lb-cpa'}})
        self.assertEqual([(m, body['pattern'], body['script'], previous) for m, _, body, previous in changes],
                         [('POST', 'live.thedemontuan.dev/ingest/*', 'edge-lb', None), ('PUT', 'live.thedemontuan.dev/*', 'edge-lb-live', 'edge-lb'),
                          ('PUT', 'cpa.thedemontuan.dev/*', 'edge-lb-cpa', 'edge-lb')])
        self.assertEqual(moved, {'edge-lb'})
        cf.routes['y.thedemontuan.dev/*'] = 'someone-else'
        with self.assertRaisesRegex(Failure, 'ROUTE_OWNERSHIP_CONFLICT:y.thedemontuan.dev'):
            edge_lb.route_changes(cf, {'thedemontuan.dev': 'z'}, {'thedemontuan.dev': {'y.thedemontuan.dev/*': 'edge-lb'}})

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

    def apply(self, cf, failing=(), **options):
        self.patch('send_worker', cf.send_worker)
        self.smokes(cf, failing)
        return edge_lb.run(cf, 'apply', **options)

    def owner_sets_secret(self, cf, script, name):
        """A secret set in the dashboard: a new version (source dash) carrying the same bindings."""
        state = cf.scripts[script]
        state['secrets'].add(name)
        state['versions'].insert(0, dict(state['versions'][0], id=script + '-dash', source='dash'))
        state['deployments'].insert(0, [(script + '-dash', 100)])

    def test_first_rollout_hands_hosts_over_before_the_old_owner_changes(self):
        cf = before_rollout()
        with self.assertRaisesRegex(Failure, 'EDGE_SECRETS_MISSING:edge-lb-live:LIVE_ANALYTICS_TOKEN'):
            self.apply(cf)
        # Both new Workers exist (so their secrets can be set), and no route moved.
        self.assertEqual([t for t in trace(cf) if t.split(' ')[0] in ('put', 'version', 'deploy', 'smoke', 'POST')], ['put edge-lb-cpa', 'put edge-lb-live'])
        self.assertTrue(all(script == 'edge-lb' for script in cf.routes.values()))
        self.owner_sets_secret(cf, 'edge-lb-live', 'LIVE_ANALYTICS_TOKEN')
        cf.events.clear()
        summary = self.apply(cf)
        self.assertEqual(trace(cf), [
            'version edge-lb-live', 'deploy edge-lb-live 100',
            'POST live.thedemontuan.dev/ingest/* edge-lb', 'PUT cpa-api.thedemontuan.dev/* edge-lb-cpa',
            'PUT live.thedemontuan.dev/* edge-lb-live', 'PUT cpa.thedemontuan.dev/* edge-lb-cpa',
            'smoke edge-lb-cpa', 'smoke edge-lb-live',
            'version edge-lb', 'deploy edge-lb 100,0', 'smoke edge-lb', 'deploy edge-lb 100',
            'schedules edge-lb-live * * * * *', 'settings edge-lb'])
        self.assertEqual(cf.routes, edge_lb.routes(edge_lb.plan())['thedemontuan.dev'])
        self.assertEqual(summary['delivered']['edge-lb'], {'version': 'edge-lb-4', 'previous': 'old', 'via': 'versions'})
        cf.events.clear()
        self.assertEqual(self.apply(cf)['uploads'], [])
        self.assertEqual(cf.events, [])

    def test_a_failed_smoke_after_a_route_move_puts_the_routes_back(self):
        cf = before_rollout()
        with self.assertRaisesRegex(Failure, 'EDGE_SMOKE_FAILED:edge-lb-cpa'):
            self.apply(cf, failing={'edge-lb-cpa'}, worker='edge-lb-cpa')
        self.assertEqual(cf.routes['cpa.thedemontuan.dev/*'], 'edge-lb')
        self.assertEqual(cf.routes['cpa-api.thedemontuan.dev/*'], 'edge-lb')
        self.assertFalse(any(t.startswith('version edge-lb') or t == 'put edge-lb' for t in trace(cf)))

    def test_a_failed_check_after_the_live_move_also_removes_the_new_ingest_route(self):
        cf = before_rollout()
        self.apply(cf, worker='edge-lb-cpa')
        with self.assertRaisesRegex(Failure, 'EDGE_SECRETS_MISSING'):
            self.apply(cf, worker='edge-lb-live')
        self.owner_sets_secret(cf, 'edge-lb-live', 'LIVE_ANALYTICS_TOKEN')
        # The ingest route did not win (edge-lb-live answered /ingest/ with 404): everything as before.
        with self.assertRaisesRegex(Failure, r'EDGE_SMOKE_FAILED:edge-lb.*routes restored'):
            self.apply(cf, failing={'edge-lb'}, worker='edge-lb-live')
        self.assertNotIn('live.thedemontuan.dev/ingest/*', cf.routes)
        self.assertEqual(cf.routes['live.thedemontuan.dev/*'], 'edge-lb')

    def test_apply_turns_on_workers_logs_for_edge_lb_only_without_invocation_logs(self):
        cf = settled()
        cf.scripts['edge-lb']['settings'] = {'observability': {'enabled': False}}
        with self.assertRaisesRegex(Failure, 'EDGE_DRIFT: .*settings_changes'):
            edge_lb.run(cf, 'survey', strict=True)
        # Logging moves no traffic: a push applies it (no rollout step needed).
        self.apply(cf, steady=True)
        self.assertEqual(trace(cf), ['settings edge-lb'])
        self.assertEqual(cf.scripts['edge-lb']['settings']['observability'], WORKERS_LOGS)
        self.assertNotIn('settings', cf.scripts['edge-lb-cpa'])
        self.assertNotIn('settings', cf.scripts['edge-lb-live'])
        cf.events.clear()
        self.apply(cf)
        self.assertEqual(cf.events, [])
        # --worker: only that Worker's settings.
        cf.scripts['edge-lb']['settings'] = {}
        self.apply(cf, worker='edge-lb-cpa')
        self.assertEqual(cf.events, [])

    def test_nothing_changed_writes_nothing(self):
        cf = settled()
        summary = self.apply(cf)
        self.assertEqual((summary['uploads'], summary['route_changes'], cf.events), ([], [], []))
        self.assertEqual(edge_lb.run(cf, 'survey', strict=True)['uploads'], [])

    def test_an_undeployed_newer_version_or_a_dashboard_edit_counts_as_changed(self):
        cf = settled()
        cf.scripts['edge-lb-cpa']['versions'].insert(0, {'id': 'failed', 'source': 'api', 'digest': 'x'})
        cf.scripts['edge-lb-live']['versions'][0]['source'] = 'dash'
        self.assertEqual(edge_lb.run(cf, 'survey')['uploads'], ['edge-lb-cpa', 'edge-lb-live'])

    def test_worker_flag_moves_only_its_hosts_and_refuses_an_old_owner_still_serving_others(self):
        cf = before_rollout()
        with self.assertRaisesRegex(Failure, 'EDGE_ROUTES_STILL_ON:edge-lb:'):
            self.apply(cf, worker='edge-lb')
        self.assertEqual(cf.events, [])
        self.apply(cf, worker='edge-lb-cpa')
        self.assertEqual(cf.routes['live.thedemontuan.dev/*'], 'edge-lb')
        cf.events.clear()
        with self.assertRaisesRegex(Failure, 'EDGE_SECRETS_MISSING:edge-lb-live'):
            self.apply(cf, worker='edge-lb-live')
        self.owner_sets_secret(cf, 'edge-lb-live', 'LIVE_ANALYTICS_TOKEN')
        cf.events.clear()
        self.apply(cf, worker='edge-lb-live')
        # The ingest route goes to edge-lb (its old version: checked by status, it stamps nothing) before live.<zone>/* moves.
        self.assertEqual([t for t in trace(cf) if 'thedemontuan.dev/' in t and t.startswith(('POST', 'PUT live'))],
                         ['POST live.thedemontuan.dev/ingest/* edge-lb', 'PUT live.thedemontuan.dev/* edge-lb-live'])
        self.assertIn(('smoke', 'edge-lb', None), cf.events)
        self.assertFalse(any(t.startswith('version edge-lb ') or t == 'version edge-lb' for t in trace(cf)))
        cf.events.clear()
        self.apply(cf, worker='edge-lb')
        self.assertEqual([t for t in trace(cf) if t.split(' ')[0] in ('version', 'deploy', 'smoke')],
                         ['version edge-lb', 'deploy edge-lb 100,0', 'smoke edge-lb', 'deploy edge-lb 100'])
        self.assertEqual(edge_lb.run(cf, 'survey', strict=True)['uploads'], [])
        with self.assertRaisesRegex(Failure, 'EDGE_DRIFT'):
            cf.scripts['edge-lb']['secrets'].discard('REPLAY_KEY')
            edge_lb.run(cf, 'survey', strict=True)

    def test_steady_apply_delivers_changed_workers_but_leaves_rollouts_to_a_person(self):
        cf = settled()
        cf.scripts['edge-lb-cpa']['versions'][0]['digest'] = 'older'
        self.apply(cf, steady=True)
        self.assertEqual(trace(cf), ['version edge-lb-cpa', 'deploy edge-lb-cpa 100,0', 'smoke edge-lb-cpa', 'deploy edge-lb-cpa 100'])
        for setup, reason in ((lambda c: c.routes.pop('cpa.thedemontuan.dev/*'), 'route cpa.thedemontuan.dev'),
                              (lambda c: c.scripts.pop('edge-lb-live'), 'new Worker edge-lb-live'),
                              (lambda c: c.scripts['edge-lb-live']['secrets'].clear(), 'secrets'),
                              (lambda c: c.scripts['edge-lb-live'].update(migration_tag=None), 'migration'),
                              (lambda c: c.scripts['edge-lb-live'].update(schedules=[]), 'schedules')):
            cf = settled()
            setup(cf)
            with self.assertRaisesRegex(Failure, 'EDGE_NEEDS_ROLLOUT: .*' + reason + '.*workflow_dispatch'):
                self.apply(cf, steady=True)
            self.assertEqual(cf.events, [])

    def test_a_steady_push_that_needs_a_rollout_names_the_next_dispatch(self):
        cf = before_rollout()
        with self.assertRaisesRegex(Failure, r'Next: run the edge-lb workflow \(workflow_dispatch\) on main with operation=apply worker=edge-lb-cpa\.$'):
            self.apply(cf, steady=True)
        self.assertEqual(cf.events, [])
        self.apply(cf, worker='edge-lb-cpa')
        cf.events.clear()
        with self.assertRaisesRegex(Failure, r'operation=apply worker=edge-lb-live; it stops at EDGE_SECRETS_MISSING until these secrets are set '
                                             r'on edge-lb-live in the dashboard: LIVE_ANALYTICS_TOKEN; then run it again\.$'):
            self.apply(cf, steady=True)
        self.assertEqual(cf.events, [])

    def test_a_token_without_route_rights_moves_no_route_and_names_the_permission(self):
        cf = before_rollout()
        respond = cf._response

        def refuse_route_writes(method, path, body):
            if method != 'GET' and '/workers/routes' in path:
                raise Failure('Cloudflare PUT ' + path + ' HTTP 403; error_codes=[10000]; required permission: ' + permission(path, method))
            return respond(method, path, body)
        cf._response = refuse_route_writes
        with self.assertRaisesRegex(Failure, 'required permission: Workers Routes: Edit'):
            self.apply(cf, worker='edge-lb-cpa')
        self.assertTrue(all(script == 'edge-lb' for script in cf.routes.values()))
        # No write that only tests a permission: the new Worker (no traffic yet) is the only change.
        self.assertEqual(trace(cf), ['put edge-lb-cpa'])

    def test_a_delivered_worker_missing_a_secret_is_not_delivered(self):
        cf = settled()
        cf.scripts['edge-lb']['versions'][0]['digest'] = 'older'
        cf.scripts['edge-lb']['secrets'].discard('REPLAY_KEY')
        with self.assertRaisesRegex(Failure, 'EDGE_SECRETS_MISSING:edge-lb:REPLAY_KEY'):
            self.apply(cf, worker='edge-lb')
        self.assertEqual(cf.events, [])
        with self.assertRaisesRegex(Failure, r'EDGE_NEEDS_ROLLOUT: secrets edge-lb:REPLAY_KEY\. Next: set these secrets on edge-lb in the dashboard: '
                                             r'REPLAY_KEY; then run the edge-lb workflow \(workflow_dispatch\) on main with operation=apply worker=edge-lb\.$'):
            self.apply(cf, steady=True)
        self.assertEqual(cf.events, [])

    def test_a_refused_two_version_deployment_names_the_direct_dispatch_and_direct_goes_through_a_check(self):
        cf = settled()
        cf.scripts['edge-lb']['versions'][0]['digest'] = 'older'
        respond = cf._response

        def refuse_splits(method, path, body):
            if method == 'POST' and path.endswith('/deployments') and len(body['versions']) > 1:
                cf.events.append((method, path, copy.deepcopy(body)))
                raise Failure('Cloudflare POST ' + path + ' HTTP 400; error_codes=[10211]')
            return respond(method, path, body)
        cf._response = refuse_splits
        with self.assertRaisesRegex(Failure, r'EDGE_SMOKE_DEPLOYMENT_REFUSED:edge-lb: .*run the edge-lb workflow \(workflow_dispatch\) on main '
                                             r'with operation=apply worker=edge-lb direct=true'):
            self.apply(cf, steady=True)
        self.assertEqual(cf.scripts['edge-lb']['deployments'][0], [('edge-lb-v0', 100)])
        cf.events.clear()
        self.apply(cf, worker='edge-lb', direct=True)
        self.assertEqual([t for t in trace(cf) if t.split(' ')[0] in ('version', 'deploy', 'smoke')],
                         ['version edge-lb', 'deploy edge-lb 100,0', 'deploy edge-lb 100', 'smoke edge-lb'])
        # A failed check gives all traffic back to the previous version at once.
        cf.scripts['edge-lb']['versions'][0]['digest'] = 'older'
        cf.events.clear()
        with self.assertRaisesRegex(Failure, 'EDGE_SMOKE_FAILED:edge-lb'):
            self.apply(cf, failing={'edge-lb'}, worker='edge-lb', direct=True)
        self.assertEqual([t for t in trace(cf) if t.startswith('deploy')], ['deploy edge-lb 100,0', 'deploy edge-lb 100', 'deploy edge-lb 100'])
        self.assertEqual(cf.scripts['edge-lb']['deployments'][0], [('edge-lb-2', 100)])

    def test_unroute_hands_a_workers_hosts_back_to_edge_lb_only_while_edge_lb_still_serves_them(self):
        cf = before_rollout()
        self.apply(cf, worker='edge-lb-cpa')
        cf.events.clear()
        summary = edge_lb.unroute(cf, 'edge-lb-cpa')
        self.assertEqual((sorted(summary['routes']), summary['edge_lb_version']), (['cpa-api.thedemontuan.dev/*', 'cpa.thedemontuan.dev/*'], 'old'))
        self.assertEqual([cf.routes['cpa.thedemontuan.dev/*'], cf.routes['cpa-api.thedemontuan.dev/*']], ['edge-lb', 'edge-lb'])
        # Its hosts checked through edge-lb, whose version from before the split stamps nothing: by status.
        self.assertEqual(cf.events[-1], ('smoke', 'edge-lb-cpa', None))
        with self.assertRaisesRegex(Failure, 'worker=edge-lb-cpa'):
            self.apply(cf, steady=True)
        with self.assertRaisesRegex(Failure, 'EDGE_NOTHING_TO_UNROUTE:edge-lb-cpa'):
            edge_lb.unroute(cf, 'edge-lb-cpa')

        # edge-lb's split version does not serve the live map any more: refused, nothing written.
        cf = settled()
        with self.assertRaisesRegex(Failure, 'EDGE_UNROUTE_REFUSED: edge-lb serves edge-lb-v0, .*operation=rollback worker=edge-lb'):
            edge_lb.unroute(cf, 'edge-lb-live')
        self.assertEqual(cf.events, [])
        # Rolled back to its version from before the split, it serves them again.
        cf.scripts['edge-lb']['versions'].append({'id': 'old', 'source': 'api', 'digest': None, 'names': MONOLITH})
        cf.scripts['edge-lb']['deployments'].insert(0, [('old', 100)])
        self.smokes(cf)
        edge_lb.unroute(cf, 'edge-lb-live')
        self.assertEqual((cf.routes['live.thedemontuan.dev/*'], cf.routes['live.thedemontuan.dev/ingest/*']), ('edge-lb', 'edge-lb'))

        # A failed check leaves the routes as they were.
        cf = settled()
        cf.scripts['edge-lb']['versions'].append({'id': 'old', 'source': 'api', 'digest': None, 'names': MONOLITH})
        cf.scripts['edge-lb']['deployments'].insert(0, [('old', 100)])
        self.smokes(cf, failing={'edge-lb-cpa'})
        with self.assertRaisesRegex(Failure, 'EDGE_SMOKE_FAILED:edge-lb-cpa.*routes restored'):
            edge_lb.unroute(cf, 'edge-lb-cpa')
        self.assertEqual(cf.routes['cpa.thedemontuan.dev/*'], 'edge-lb-cpa')

    def test_rollback_returns_to_the_previous_single_version(self):
        cf = settled()
        cf.scripts['edge-lb']['deployments'][:0] = [[('v3', 100)], [('edge-lb-v0', 100), ('v3', 0)]]
        self.smokes(cf)
        summary = edge_lb.rollback(cf, 'edge-lb')
        self.assertEqual((summary['from'], summary['to']), ('v3', 'edge-lb-v0'))
        self.assertEqual(self.deployments(cf), [[{'version_id': 'edge-lb-v0', 'percentage': 100}]])
        self.assertIn(('smoke', 'edge-lb', None), cf.events)
        edge_lb.rollback(cf, 'edge-lb', 'v1')
        self.assertEqual(self.deployments(cf)[-1], [{'version_id': 'v1', 'percentage': 100}])
        cf.scripts['edge-lb-cpa']['deployments'] = [[('only', 100)]]
        with self.assertRaisesRegex(Failure, 'EDGE_NO_PREVIOUS_VERSION:edge-lb-cpa'):
            edge_lb.rollback(cf, 'edge-lb-cpa')

    def test_offline_plan_names_the_workers_a_change_uploads(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for name in ('hosts', 'registry', 'ansible/host_vars', 'cloudflare/edge-lb'):
                shutil.copytree(edge_lb.ROOT / name, base / name)
            self.assertEqual(edge_lb.offline(base)['uploads'], [])
            (base / 'cloudflare/edge-lb/cpa.mjs').write_text('// older\n')
            self.assertEqual(edge_lb.offline(base)['uploads'], ['edge-lb-cpa'])
            (base / 'cloudflare/edge-lb/cpa.mjs').unlink()
            (base / 'cloudflare/edge-lb/live.html').write_text('older')
            self.assertEqual(edge_lb.offline(base)['uploads'], ['edge-lb-cpa', 'edge-lb-live'])
            # A base this code cannot read (no hosts for the registry's apps): every Worker counts as changed.
            shutil.rmtree(base / 'hosts')
            self.assertEqual(edge_lb.offline(base)['uploads'], list(edge_lb.WORKERS))

    def test_the_command_line_refuses_options_that_do_not_fit_and_plans_offline(self):
        self.addCleanup(setattr, sys, 'argv', sys.argv)
        for argv in (['rollback'], ['survey', '--worker', 'edge-lb'], ['apply', '--steady', '--worker', 'edge-lb'], ['apply', '--force'],
                     ['plan'], ['survey', '--base', '.'], ['rollback', '--worker', 'edge-lb', '--version', 'x'], ['apply', '--strict'],
                     ['unroute'], ['unroute', '--worker', 'edge-lb'], ['apply', '--direct'], ['apply', '--steady', '--direct'],
                     ['survey', '--direct']):
            sys.argv = ['edge_lb.py', '--operation', *argv]
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                edge_lb.main()
        sys.argv = ['edge_lb.py', '--operation', 'plan', '--base', str(edge_lb.ROOT)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            edge_lb.main()
        self.assertEqual(json.loads(out.getvalue())['uploads'], [])

    def test_an_upload_answered_by_an_error_page_reports_its_status_and_a_short_body(self):
        def gateway(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 502, 'Bad Gateway', None, io.BytesIO(b'<html>' + b'x' * 500 + b'</html>'))
        self.patch('urllib', type('U', (), {'request': type('R', (), {'urlopen': staticmethod(gateway), 'Request': urllib.request.Request}),
                                            'error': urllib.error}))
        with self.assertRaisesRegex(Failure, r'^WORKER_UPLOAD_FAILED: HTTP 502 <html>x{100,200}$'):
            edge_lb.send_worker(Cloudflare(), 'PUT', '/accounts/a/workers/scripts/edge-lb', {'bindings': []}, [])

        def page(request, timeout):
            return io.BytesIO(b'<html>maintenance</html>')
        self.patch('urllib', type('U', (), {'request': type('R', (), {'urlopen': staticmethod(page), 'Request': urllib.request.Request}),
                                            'error': urllib.error}))
        with self.assertRaisesRegex(Failure, r'^WORKER_UPLOAD_FAILED: not JSON: <html>maintenance</html>$'):
            edge_lb.send_worker(Cloudflare(), 'PUT', '/accounts/a/workers/scripts/edge-lb', {'bindings': []}, [])

    def test_permission_names_the_worker_route_and_queue_scopes(self):
        self.assertEqual(permission('/accounts/a/workers/scripts/edge-lb/versions', 'POST'), 'Workers Scripts: Edit')
        self.assertEqual(permission('/accounts/a/workers/scripts', 'GET'), 'Workers Scripts: Read')
        self.assertEqual(permission('/zones/z/workers/routes', 'GET'), 'Workers Routes: Read')
        self.assertEqual(permission('/zones/z/workers/routes/r', 'PUT'), 'Workers Routes: Edit')
        self.assertEqual(permission('/accounts/a/queues', 'POST'), 'Queues: Edit')


if __name__ == '__main__':
    unittest.main()
