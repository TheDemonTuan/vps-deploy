import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import route
from core import Failure, digest

ROOT = Path(__file__).resolve().parents[1]
GENERATION = '0123456789abcdef0123456789abcdef'
PROFILE = {
    'app': 'mc-hub-api', 'route_name': 'mc-hub-api.yml', 'platform_ref': 'a' * 40,
    'api_host': 'api.test.invalid', 'dashboard_host': '',
    'dashboard_alias_host': '',
    'registration': {'manifest': {'runtime': {'port': 8080}, 'health': {'path': '/healthz'}},
                     'route': {'generation_header': 'X-MC-Hub-API-Route-Generation',
                               'required_middlewares': ['security-headers', 'deny-internal']}},
    'host_registration': {'traefik': {'container': 'edge-traefik', 'mount': '/etc/traefik/dynamic'}},
}


def rendered():
    return subprocess.check_output(['bash', str(ROOT / 'apps/mc-hub-api/adapter.sh'), 'blue', GENERATION,
                                    PROFILE['dashboard_host'], PROFILE['dashboard_alias_host'], PROFILE['api_host']])


class RoutePolicy(unittest.TestCase):
    def test_registered_identity_and_exact_url(self):
        raw = rendered()
        self.assertEqual(route.route_state(raw, PROFILE), ('blue', GENERATION))
        for bad in (raw.replace(b':8080', b':18081'), raw.replace(b'X-MC-Hub-API-Route-Generation', b'X-Demo-Route-Generation')):
            with self.subTest(bad=bad[:40]), self.assertRaises(Failure):
                route.route_state(bad, PROFILE)

    def test_preflight_checks_definitions_collision_permissions_and_file_set(self):
        with tempfile.TemporaryDirectory() as root, patch.object(route, 'trusted_path', side_effect=lambda path, directory=False: path), patch.object(route, 'render', return_value=rendered()):
            directory = Path(root)
            target = directory / PROFILE['route_name']
            target.write_bytes(rendered())
            target.chmod(0o644)
            shared = directory / 'shared.yml'
            shared.write_bytes(b'http:\n  middlewares:\n    security-headers: {headers: {}}\n    deny-internal: {headers: {}}\n')
            shared.chmod(0o644)
            def mock_docker(*args):
                if len(args) >= 4 and args[:3] == ('exec', 'edge-traefik', 'cat'):
                    rel = args[3].replace('/etc/traefik/dynamic/', '')
                    return (directory / rel).read_text()
                return ''
            with patch.object(route, 'docker', side_effect=mock_docker):
                _, raw, hashes = route.preflight(directory, PROFILE)
                self.assertEqual(digest(raw), digest(rendered()))
                route.unchanged(hashes, directory, PROFILE['route_name'])
                other = directory / 'other.yml'
                other.write_bytes(b'http: {routers: {unrelated: {rule: "Host(`other.test`)"}}}\n')
                other.chmod(0o644)
                with self.assertRaisesRegex(Failure, 'SHARED_ROUTE_CHANGED'):
                    route.unchanged(hashes, directory, PROFILE['route_name'])
                other.unlink()
                shared.chmod(0o600)
                with self.assertRaisesRegex(Failure, 'ROUTE_UNREADABLE'):
                    route.preflight(directory, PROFILE)
                shared.chmod(0o644)
                shared.write_bytes(b'# deny-internal: security-headers:\nhttp: {middlewares: {}}\n')
                with self.assertRaisesRegex(Failure, 'MIDDLEWARE_MISSING'):
                    route.preflight(directory, PROFILE)
                shared.write_bytes(b'http: {middlewares: {security-headers: {}, deny-internal: {}}, routers: {mc-hub-api-fallback: {}}}\n')
                with self.assertRaisesRegex(Failure, 'ROUTE_COLLISION'):
                    route.preflight(directory, PROFILE)
                shared.unlink()
                target.chmod(0o600)
                with self.assertRaisesRegex(Failure, 'ROUTE_UNREADABLE'):
                    route.preflight(directory, PROFILE)
                target.chmod(0o644)
                shared = directory / 'shared.yml'
                shared.write_bytes(b'http:\n  middlewares:\n    security-headers: {headers: {}}\n    deny-internal: {headers: {}}\n')
                shared.chmod(0o644)
            with patch.object(route, 'docker', return_value='corrupted'):
                with self.assertRaisesRegex(Failure, 'TRAEFIK_UNREADABLE'):
                    route.preflight(directory, PROFILE)

    def test_custom_probe_and_duplicate_or_cached_ack(self):
        helper = ROOT / 'lib/traefik.sh'
        with tempfile.TemporaryDirectory() as root:
            curl = Path(root) / 'curl'
            curl.write_text('''#!/usr/bin/env bash
set -eu
while (( $# )); do
  case "$1" in
    --dump-header) headers="$2"; shift 2 ;;
    --output) body="$2"; shift 2 ;;
    *) url="$1"; shift ;;
  esac
done
[[ $url == https://demo.fixture.test/healthz\\?deploy_probe=* ]] || exit 1
printf 'HTTP/2 200\\r\\ncache-control: no-store\\r\\nX-Demo-Route-Generation: 0123456789abcdef0123456789abcdef\\r\\n%s\\r\\n' "${EXTRA_HEADER:-}" > "$headers"
printf '{"ok":true,"deployment_slot":"green"}' > "$body"
printf 200
''')
            curl.chmod(0o755)
            args = ['bash', str(helper), 'probe', 'demo.fixture.test', '/healthz', 'X-Demo-Route-Generation']
            env = dict(os.environ, PATH=root + os.pathsep + os.environ['PATH'])
            result = subprocess.run(args, env=env, capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, 'green ' + GENERATION))
            for extra in ('X-Demo-Route-Generation: ' + GENERATION, 'Age: 1'):
                with self.subTest(extra=extra):
                    result = subprocess.run(args, env=dict(env, EXTRA_HEADER=extra), capture_output=True)
                    self.assertNotEqual(result.returncode, 0)

    def test_verify_parses_counters_and_samples(self):
        metrics = '''# TYPE traefik_service_requests_total counter
traefik_service_requests_total{code="200",method="GET",protocol="http",service="mc-hub-service@file"} 120
traefik_service_requests_total{code="503",method="GET",protocol="http",service="mc-hub-service@file"} 3
traefik_service_requests_total{code="502",method="GET",protocol="http",service="mc-hub-api-service@file"} 40
traefik_service_requests_total{code="200",method="GET",protocol="http",service="mc-hub-api-service@file"} 900
traefik_service_request_duration_seconds_count{code="200",method="GET",protocol="http",service="mc-hub-service@file"} 120
'''
        profile = dict(PROFILE, app='mc-hub', api_host='thedemontuan.dev',
                       host_registration=dict(PROFILE['host_registration'], edge={'id': 'n1', 'weight': 50}),
                       registration=dict(PROFILE['registration'], verify={'paths': ['/', '/rss.xml']}))
        answers = iter(['200 0.120', '503 0.040', '000 5.001'] * 2)
        calls = []

        def curl(*argv, **_):
            calls.append(argv)
            return next(answers)
        with patch.object(route, 'metrics', return_value=metrics), patch.object(route, 'command', side_effect=curl):
            result = route.verify(profile)
        self.assertEqual(result['counters'], {'requests': 123, 'errors': 3})
        self.assertEqual(result['samples'], {path: [[200, 120], [503, 40], [0, 5001]] for path in ('/', '/rss.xml')})
        self.assertIn('X-Edge-Node: n1', calls[0])
        self.assertEqual(calls[0][-1], 'https://thedemontuan.dev/')
        with patch.object(route, 'metrics', side_effect=OSError), patch.object(route, 'command', side_effect=subprocess.TimeoutExpired('curl', 8)):
            result = route.verify(profile)
        self.assertIsNone(result['counters'])
        self.assertEqual(result['samples']['/'][0][0], 0)
        # No registry verify paths: the node samples its health path on the app's own host.
        with patch.object(route, 'metrics', return_value=''), patch.object(route, 'command', return_value='200 0.010') as fake:
            result = route.verify(PROFILE)
        self.assertEqual((result['samples'], result['counters']), ({'/healthz': [[200, 10]] * 3}, {'requests': 0, 'errors': 0}))
        self.assertEqual(fake.call_args.args[-1], 'https://api.test.invalid/healthz')

    def test_probe_input_rejected_before_network(self):
        helper = ROOT / 'lib/traefik.sh'
        for path, header in (('/healthz?unsafe=1', 'X-Demo-Route-Generation'), ('/a/../healthz', 'X-Demo-Route-Generation'), ('/healthz', 'Bad:Header')):
            with self.subTest(path=path, header=header):
                result = subprocess.run(['bash', str(helper), 'probe', 'demo.fixture.test', path, header], capture_output=True)
                self.assertEqual(result.returncode, 2)

    def test_probe_retries_a_dropped_probe_then_reports_public_health(self):
        profile = dict(PROFILE, registration=dict(PROFILE['registration'], manifest=dict(PROFILE['registration']['manifest'], strategy='blue-green')))
        dropped = Failure('COMMAND_FAILED')
        cases = (([dropped, subprocess.TimeoutExpired('bash', 8), 'green ' + GENERATION], 3, ('green', GENERATION), 3),
                 ([dropped] * 3, 3, 'PUBLIC_HEALTH', 3),
                 (['garbage'] * 3, 3, 'PUBLIC_HEALTH', 3),
                 ([dropped, 'green ' + GENERATION], 1, 'PUBLIC_HEALTH', 1))
        for answers, attempts, expected, calls in cases:
            with self.subTest(answers=answers, attempts=attempts), patch.object(route.time, 'sleep'), \
                    patch.object(route, 'command', side_effect=answers) as fake:
                if expected == 'PUBLIC_HEALTH':
                    with self.assertRaisesRegex(Failure, 'PUBLIC_HEALTH'):
                        route.probe(profile, attempts=attempts)
                else:
                    self.assertEqual(route.probe(profile, attempts=attempts), expected)
                self.assertEqual(fake.call_count, calls)

    def test_cutover_acknowledges_through_this_node_only(self):
        # Behind the edge load balancer an unpinned probe may reach another node and its generation.
        helper = ROOT / 'lib/traefik.sh'
        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            (base / 'curl').write_text('''#!/usr/bin/env bash
generation=ffffffffffffffffffffffffffffffff
while (( $# )); do
  case "$1" in
    --dump-header) headers="$2"; shift 2 ;;
    --output) body="$2"; shift 2 ;;
    -H) [[ $2 == "X-Edge-Node: n1" ]] && generation=0123456789abcdef0123456789abcdef; shift 2 ;;
    *) shift ;;
  esac
done
printf 'HTTP/2 200\\r\\ncache-control: no-store\\r\\nX-Demo-Route-Generation: %s\\r\\n\\r\\n' "$generation" > "$headers"
printf '{"ok":true,"deployment_slot":"green"}' > "$body"
printf 200
''')
            (base / 'curl').chmod(0o755)
            (base / 'publish.py').write_text('')
            route_file = base / 'route.yml'
            route_file.write_text('new')
            args = ['bash', str(helper), 'cutover', 'demo.fixture.test', str(route_file), str(route_file), str(route_file),
                    'a' * 64, 'b' * 64, 'blue', 'c' * 32, 'green', GENERATION, str(base / 'publish.py'),
                    '/healthz', 'X-Demo-Route-Generation', '3']
            env = dict(os.environ, PATH=root + os.pathsep + os.environ['PATH'])
            self.assertEqual(subprocess.run(args, env=dict(env, EDGE_NODE='n1'), capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run(args, env=env, capture_output=True).returncode, 0)


if __name__ == '__main__':
    unittest.main()
