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

    def test_permission_names_the_worker_route_and_queue_scopes(self):
        self.assertEqual(permission('/accounts/a/workers/scripts/edge-lb/versions', 'POST'), 'Workers Scripts: Edit')
        self.assertEqual(permission('/accounts/a/workers/scripts', 'GET'), 'Workers Scripts: Read')
        self.assertEqual(permission('/zones/z/workers/routes', 'GET'), 'Workers Routes: Read')
        self.assertEqual(permission('/zones/z/workers/routes/r', 'PUT'), 'Workers Routes: Edit')
        self.assertEqual(permission('/accounts/a/queues', 'POST'), 'Queues: Edit')


if __name__ == '__main__':
    unittest.main()
