#!/usr/bin/env python3
"""Edge load balancer for apps that run on several nodes (registry `replica_hosts`).

Source of truth: hosts/<node>.yml `edge` (id, tunnel, weight) and registry/<app>.yml `balance`, plus
CLIProxyAPI's two hosts on the nodes with `cliproxyapi: true` in ansible/host_vars (any node, no lease).
`--operation render` writes edge-lb/config.mjs (committed; a test keeps it equal to the
registry). Three Workers share it, each uploaded with only its own hosts (worker_config) and
modules (WORKERS), so a change to one leaves the others alone (platform/README.md "Change
weights, rules or nodes"):
- `edge-lb`: the balanced sites (mc-hub, mc-hub-api) with their R2 bindings; with a `lease` the
  Durable Object class Lease, the queue `edge-lb-writes` and its consumer, a cron trigger every
  minute; the rate limit WRITE_LIMIT (every write from one address: 60 a minute per Cloudflare
  location); and the live map's CrowdSec ingest (route INGEST: its key derives from NODE_KEY);
- `edge-lb-cpa`: CLIProxyAPI's hosts;
- `edge-lb-live`: the live map on LIVE['host'] (platform/README.md "Live map"): the Durable Object
  class Live, a cron trigger every minute and LIVE_ZONES (every zone of the account).
All write the Analytics Engine dataset `edge_lb`. Routes are <hostname>/* (Workers Paid) and fail
open: if a Worker cannot run, the hostname's own DNS record (the primary node's tunnel) serves
everything, as before balancing. Other routes of those hostnames that run none of these Workers
are removed. DNS and tunnels are OpenTofu's (cloudflare/tofu).
`plan` (no Cloudflare access) names the Workers a change uploads; `survey` reports what `apply`
would do; `apply` uploads only the Workers whose contents changed (their DEPLOY_DIGEST), each
smoke-checked on its real hosts before it takes traffic, and moves routes before the Worker that
gives them up changes; `rollback` returns one Worker to its previous version. Production runs
them from .github/workflows/edge-lb.yml. Worker secrets (set once, kept across uploads): SECRETS;
`survey` lists missing ones. edge-lb's Workers Logs (OBSERVABILITY) are a script setting any apply
sets. `stats` sums the last hour per node.
Adding a node: hosts/<node>.yml with `edge` and the apps it runs, the host in each app's
`replica_hosts`, node bootstrap (platform/README.md); then render, commit, push.
"""
import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
from core import Failure as CoreFailure, app_hosts, app_registration, host_registration, parse_yaml  # noqa: E402
from tunnel_api import Client, Failure, inventory_list, permission  # noqa: E402

WORKER = Path(__file__).with_name('edge-lb')
SCRIPT = 'edge-lb'            # mc-hub, mc-hub-api, and the live map's CrowdSec ingest (Lease, queue, cron)
CPA_SCRIPT = 'edge-lb-cpa'    # CLIProxyAPI
LIVE_SCRIPT = 'edge-lb-live'  # the live map (Durable Object Live, its own cron)
# Each Worker's modules, its entry first (config.mjs, filtered to its hosts, is always added). In
# delivery order: a Worker bound to another's Durable Object goes after it.
WORKERS = {CPA_SCRIPT: ('cpa.mjs', 'balance.mjs', 'version.mjs'),
           LIVE_SCRIPT: ('live.mjs', 'clean.mjs', 'version.mjs', 'live.html'),
           SCRIPT: ('index.mjs', 'balance.mjs', 'feed.mjs', 'clean.mjs', 'version.mjs')}
COMPATIBILITY_DATE = '2025-09-01'
QUEUE = 'edge-lb-writes'
DATASET = 'edge_lb'
# Durable Object classes in creation order: an upload applies the steps after the deployed tag.
MIGRATIONS = {SCRIPT: (('v1', ['Lease']), ('v2', ['Live'])), LIVE_SCRIPT: (('v1', ['Live']),)}
# Secrets each Worker needs (set by hand, kept across uploads); edge-lb's only with a lease.
SECRETS = {SCRIPT: ('NODE_KEY', 'REPLAY_KEY', 'TELEGRAM_CHAT_ID', 'TELEGRAM_TOKEN'), CPA_SCRIPT: (), LIVE_SCRIPT: ('LIVE_ANALYTICS_TOKEN',)}
CRON = '* * * * *'
# Workers Logs: a script setting (script-settings), not part of a version, so it moves no traffic and a
# push applies it. edge-lb only, and only its own JSON lines (health checks, votes, failovers): an
# invocation log may hold request headers (a lease renewal's NODE_KEY); edge-lb-cpa logs nothing itself.
# Only the API's required fields (sampling defaults to all), so drift never hangs on an unechoed default.
OBSERVABILITY = {SCRIPT: {'enabled': True, 'logs': {'enabled': True, 'invocation_logs': False}}}
# Namespace ids are account-wide integers; readers' writes peaked at 28 a minute per address.
WRITE_LIMIT = {'type': 'ratelimit', 'name': 'WRITE_LIMIT', 'namespace_id': '1101', 'simple': {'limit': 60, 'period': 60}}
METRICS = {'type': 'analytics_engine', 'name': 'METRICS', 'dataset': DATASET}
VERSION = {'type': 'version_metadata', 'name': 'VERSION'}
# The digest of what apply uploaded rides along as a binding of that version (apply's read-back: deployed()).
DIGEST = 'DEPLOY_DIGEST'
# A new version's share while it is smoke-checked: the version-overrides docs deploy it at 0%; the
# API reference lists 0.01 as the least share. If the API refuses 0, 0.01 (1 request in 10,000).
SMOKE_PERCENT = 0
SMOKE_SECONDS = 30


# CLIProxyAPI's two hosts (platform/README.md "CLIProxyAPI"): every node whose ansible host_vars set
# `cliproxyapi: true` takes any request (Home holds the state), so the Worker keeps each client on its
# node and moves it only while that node fails (rules `any_node`).
CLIPROXYAPI_SITES = ('cpa-api.thedemontuan.dev', 'cpa.thedemontuan.dev')
# The live map: its host and the Access app that guards /full (AUD: `tofu output live_full_aud`).
LIVE = {'host': 'live.thedemontuan.dev', 'access': {'team': 'thedemontuan.cloudflareaccess.com',
                                                   'aud': '88100c28b58f8b6ca6ac8b0b1985fbf7ba3808fbf42b85c97a70ea93084102fa'}}
# CrowdSec's alerts (key derived from NODE_KEY) stay with edge-lb: the more specific route wins.
INGEST = LIVE['host'] + '/ingest/*'
# What apply checks on the real hosts before a version gets traffic (and after a route moves):
# (method, URL, status). cpa. and live.../full/ answer from Access before any Worker runs.
SMOKE = {SCRIPT: (('GET', 'https://thedemontuan.dev/', 200), ('GET', 'https://thedemontuan.dev/api/posts?limit=1', 200),
                  ('GET', 'https://api.thedemontuan.dev/healthz', 200), ('POST', 'https://live.thedemontuan.dev/ingest/crowdsec', 403)),
         CPA_SCRIPT: (('GET', 'https://cpa-api.thedemontuan.dev/v1/models', 401),),
         LIVE_SCRIPT: (('GET', 'https://live.thedemontuan.dev/', 200),)}


def plan(root=ROOT):
    hosts = {path.stem: host_registration(root, path.stem) for path in sorted((root / 'hosts').glob('*.yml'))}
    nodes, sites, rules, buckets, tunnels = {}, {}, {}, {}, {}

    def node(record):
        # shortcut: the node's egress address is its ssh.address (true for Oracle public IPs); the
        # Worker accepts X-Edge-Node only from it. Give hosts an explicit egress IP if that changes.
        edge = dict(record['edge'], ip=record['ssh']['address'], name=record['host'])
        if nodes.setdefault(edge['id'], edge) != edge:
            raise Failure('EDGE_NODE_ID_REUSED:' + edge['id'])
        return edge['id']

    for path in sorted((root / 'registry').glob('*.yml')):
        registration = app_registration(root, path.stem)
        if 'balance' not in registration:
            continue
        app, balance, ids, bindings = path.stem, registration['balance'], [], []
        for name in app_hosts(registration):
            record = hosts.get(name)
            if not record or 'edge' not in record or app not in record['apps']:
                raise Failure('EDGE_NODE_REQUIRED:' + app + '@' + name)
            ids.append(node(record))
            bindings.append(record['apps'][app]['api_host'])
        site = bindings[0]
        if len(set(bindings)) != 1 or site in sites:
            raise Failure('EDGE_SITE_POLICY:' + app)
        # shortcut: zone = last two labels (thedemontuan.dev); apply checks it against the account's zones.
        zone = '.'.join(site.split('.')[-2:])
        sites[site] = {'zone': zone, 'primary': ids[0], 'nodes': ids, 'rules': app, 'lease': balance.get('lease')}
        rules[app] = {'primary_paths': balance['primary_paths'], 'primary_cookies': balance.get('primary_cookies', []),
                      'sticky_seconds': balance.get('sticky_seconds', 0), 'fanout': balance.get('fanout', []),
                      'public_bucket': balance.get('public_bucket'), 'queue_paths': balance.get('queue_paths', []),
                      'immutable_paths': balance.get('immutable_paths', []), 'edge_cache': balance.get('edge_cache')}
        bucket = balance.get('public_bucket')
        if bucket and buckets.setdefault(bucket['binding'], bucket['bucket']) != bucket['bucket']:
            raise Failure('EDGE_BUCKET_BINDING_REUSED:' + bucket['binding'])
        for node_id in ids:
            tunnels.setdefault(node_id, set()).add(site)
    cpa = []
    for path in sorted((root / 'ansible/host_vars').glob('*.yml')):
        if parse_yaml(path.read_bytes()).get('cliproxyapi') is True:
            record = hosts.get(path.stem)
            if not record or 'edge' not in record:
                raise Failure('EDGE_NODE_REQUIRED:cliproxyapi@' + path.stem)
            cpa.append(node(record))
    if cpa:
        rules['cliproxyapi'] = {'any_node': True}
        for site in CLIPROXYAPI_SITES:
            sites[site] = {'zone': 'thedemontuan.dev', 'primary': cpa[0], 'nodes': cpa, 'rules': 'cliproxyapi', 'lease': None}
            for node_id in cpa:
                tunnels.setdefault(node_id, set()).add(site)
    worker = {'nodes': {node: {key: nodes[node][key] for key in ('weight', 'ip', 'name', 'location') if key in nodes[node]} for node in sorted(tunnels)},
              'sites': sites, 'rules': rules, 'live': LIVE}
    return {'worker': worker, 'buckets': buckets, 'leased': any(site['lease'] for site in sites.values()),
            'tunnels': {node: (nodes[node]['tunnel'], sorted(hostnames)) for node, hostnames in tunnels.items()}}


def module(worker):
    # A JS module: the Workers upload API takes no JSON modules.
    return 'export default ' + json.dumps(worker, indent=2, sort_keys=True) + ';\n'


def rendered(root=ROOT):
    return module(plan(root)['worker'])


def owner(site):
    return CPA_SCRIPT if site['rules'] == 'cliproxyapi' else SCRIPT


def routes(edge):
    """The routes apply wants: zone -> pattern -> Worker."""
    wanted = {}
    for host, site in edge['worker']['sites'].items():
        wanted.setdefault(site['zone'], {})[host + '/*'] = owner(site)
    live_zone = LIVE['host'].split('.', 1)[1]
    wanted.setdefault(live_zone, {}).update({LIVE['host'] + '/*': LIVE_SCRIPT, INGEST: SCRIPT})
    return wanted


def worker_config(worker, script):
    """config.mjs of one Worker: only its sites, their rules and nodes (the committed file has all)."""
    if script == LIVE_SCRIPT:
        # Nodes for the map's labels and the event filter; no weight, so a weight change leaves it alone.
        return {'nodes': {node: {key: value for key, value in record.items() if key in ('ip', 'name', 'location')}
                          for node, record in worker['nodes'].items()}, 'live': worker['live']}
    sites = {host: site for host, site in worker['sites'].items() if owner(site) == script}
    if script == CPA_SCRIPT:
        nodes = {node for site in sites.values() for node in site['nodes']}
        return {'nodes': {node: record for node, record in worker['nodes'].items() if node in nodes}, 'sites': sites,
                'rules': {site['rules']: worker['rules'][site['rules']] for site in sites.values()}}
    # Every node: the ingest takes CrowdSec's alerts from any node's address.
    return {'nodes': worker['nodes'], 'sites': sites, 'rules': {site['rules']: worker['rules'][site['rules']] for site in sites.values()},
            'live': {'host': worker['live']['host']}}


def zones(client, wanted=None):
    """Zone ids by name in this account: the wanted ones (all must exist), or every one."""
    found = {zone['name']: zone['id'] for zone in inventory_list(client.get('/zones?per_page=50'))
             if zone.get('account', {}).get('id') == client.account and (wanted is None or zone.get('name') in wanted)}
    if wanted is not None and set(found) != set(wanted):
        raise Failure('EDGE_ZONE_NOT_IN_ACCOUNT:' + ','.join(sorted(set(wanted) - set(found))))
    return found



def route_changes(client, zone_ids, wanted):
    """Route writes that make the zones match `wanted`, (method, path, body, previous Worker), the most
    specific pattern first; and our Workers that hand a route over to another of ours."""
    changes, moved, ours = [], set(), (None, '', *WORKERS)
    for zone, patterns in wanted.items():
        path = '/zones/' + zone_ids[zone] + '/workers/routes'
        existing = {route['pattern']: route for route in inventory_list(client.get(path))}
        for pattern, script in patterns.items():
            route = existing.get(pattern)
            if route and route.get('script') not in ours:
                raise Failure('ROUTE_OWNERSHIP_CONFLICT:' + pattern)
            body = {'pattern': pattern, 'request_limit_fail_open': True, 'script': script}
            if not route:
                changes.append(('POST', path, body, None))
            elif (route.get('script'), route.get('request_limit_fail_open')) != (script, True):
                changes.append(('PUT', path + '/' + route['id'], body, route.get('script')))
                if route.get('script') in WORKERS and route.get('script') != script:
                    moved.add(route['script'])
        # A narrower route on a balanced hostname would take its paths away from the Worker.
        hosts = tuple(pattern[:-1] for pattern in patterns)
        for pattern, route in existing.items():
            if pattern not in patterns and pattern.startswith(hosts) and route.get('script') in ours:
                changes.append(('DELETE', path + '/' + route['id'], {'pattern': pattern}, route.get('script')))
    # live.<zone>/ingest/* is in place before live.<zone>/* changes hands.
    changes.sort(key=lambda change: -len(change[2]['pattern']))
    return changes, moved


def holders(client, zone_ids, wanted):
    """Our Workers that hold a route now."""
    return {route.get('script') for zone in wanted
            for route in inventory_list(client.get('/zones/' + zone_ids[zone] + '/workers/routes'))} & set(WORKERS)


def revert(client, applied):
    """Routes back as they were after a failed check (deleted narrower routes stay deleted)."""
    failed = []
    for method, path, body, previous in reversed(applied):
        try:
            if method == 'PUT':
                client.request('PUT', path, dict(body, script=previous))
            elif method == 'POST':
                route = next(r for r in inventory_list(client.get(path)) if r['pattern'] == body['pattern'])
                client.request('DELETE', path + '/' + route['id'])
        except (Failure, StopIteration) as error:
            failed.append(body['pattern'] + ' (' + (str(error) or 'gone') + ')')
    return failed


def result(client, method, path, body=None):
    """Whole `result` of endpoints outside tunnel_api's pagination policy (one page each)."""
    return client._response(method, path, body)[0]['result']


def bindings(edge, migration_tag, live_zones=(), script=SCRIPT):
    """Upload metadata of one Worker (without its DEPLOY_DIGEST); migrations past the deployed tag."""
    if script == CPA_SCRIPT:
        own = [METRICS]
    elif script == LIVE_SCRIPT:
        own = [{'type': 'durable_object_namespace', 'name': 'LIVE', 'class_name': 'Live'},
               {'type': 'plain_text', 'name': 'LIVE_ZONES', 'text': json.dumps(sorted(live_zones))}]
    else:
        own = [{'type': 'r2_bucket', 'name': name, 'bucket_name': bucket} for name, bucket in sorted(edge['buckets'].items())] + [
            METRICS, WRITE_LIMIT, {'type': 'durable_object_namespace', 'name': 'LIVE', 'class_name': 'Live', 'script_name': LIVE_SCRIPT}]
        if edge['leased']:
            own += [{'type': 'durable_object_namespace', 'name': 'LEASE', 'class_name': 'Lease'},
                    {'type': 'queue', 'name': 'WRITES', 'queue_name': QUEUE}]
    metadata = {'main_module': WORKERS[script][0], 'compatibility_date': COMPATIBILITY_DATE, 'keep_bindings': ['secret_text'],
                'bindings': own + [VERSION]}
    steps = MIGRATIONS.get(script, ())
    tags = [tag for tag, _ in steps]
    done = tags.index(migration_tag) + 1 if migration_tag in tags else 0
    if done < len(tags):
        metadata['migrations'] = {'new_tag': tags[-1], 'steps': [{'new_sqlite_classes': classes} for _, classes in steps[done:]],
                                  **({'old_tag': migration_tag} if done else {})}
    return metadata


def parts(edge, script, worker_dir=WORKER):
    """The modules one Worker uploads: (name, content type, bytes), config.mjs filtered to it."""
    files = [('config.mjs', 'application/javascript+module', module(worker_config(edge['worker'], script)).encode())]
    # text/plain: a Text module, imported as a string
    return files + [(name, 'text/plain' if name.endswith('.html') else 'application/javascript+module', (worker_dir / name).read_bytes())
                    for name in WORKERS[script]]


def digest(metadata, files):
    """What a Worker's upload holds, migrations aside (they depend on the deployed tag, not on the Worker)."""
    content = hashlib.sha256(json.dumps({key: value for key, value in metadata.items() if key != 'migrations'},
                                        sort_keys=True, separators=(',', ':')).encode())
    for name, kind, data in files:
        content.update(b'\0'.join((name.encode(), kind.encode(), str(len(data)).encode(), data)))
    return content.hexdigest()


def lacks(got, want):
    """Whether `got` misses part of `want` (Cloudflare answers with more keys than apply sets)."""
    if isinstance(want, dict):
        return not isinstance(got, dict) or any(lacks(got.get(key), value) for key, value in want.items())
    return got != want


def script_path(client, script):
    return '/accounts/' + client.account + '/workers/scripts/' + script


def deployed(client, script):
    """The version serving the Worker, and the digest apply uploaded with it.

    Documented reads only: the first deployment serves traffic, the first version is the newest.
    /settings does not say which version it describes, so its DEPLOY_DIGEST counts only while
    the newest version is the one serving all traffic; otherwise digest is None (apply uploads)."""
    path = script_path(client, script)
    deployments = result(client, 'GET', path + '/deployments')['deployments']
    serving = deployments[0]['versions'] if deployments else []
    items = result(client, 'GET', path + '/versions')['items']
    state = {'version': max(serving, key=lambda v: v['percentage'])['version_id'] if serving else None,
             'latest': items[0]['id'] if items else None, 'digest': None, 'source': None, 'split': len(serving) > 1}
    if state['version'] and state['latest'] == state['version'] and not state['split']:
        state['source'] = items[0].get('metadata', {}).get('source')
        state['digest'] = next((b.get('text') for b in result(client, 'GET', path + '/settings').get('bindings', [])
                                if b.get('type') == 'plain_text' and b.get('name') == DIGEST), None)
    return state


def send_worker(client, method, path, metadata, files):
    """Multipart Worker upload: PUT a script (deployed at once) or POST one of its versions (no traffic)."""
    parts = [('metadata', 'metadata.json', 'application/json', json.dumps(metadata).encode())] + [(n, n, k, d) for n, k, d in files]
    boundary = uuid.uuid4().hex
    body = b''.join(b'--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: %s\r\n\r\n%s\r\n'
                    % (boundary.encode(), name.encode(), filename.encode(), kind.encode(), data)
                    for name, filename, kind, data in parts) + b'--%s--\r\n' % boundary.encode()
    request = urllib.request.Request('https://api.cloudflare.com/client/v4' + path, data=body, method=method,
                                     headers={'Authorization': 'Bearer ' + client.token, 'Content-Type': 'multipart/form-data; boundary=' + boundary})
    def short(raw):
        return raw[:200].decode(errors='replace')

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read(1 << 20)
    except urllib.error.HTTPError as error:
        raw = error.read(1 << 20)
        try:
            codes = [item.get('code') for item in json.loads(raw or b'{}').get('errors', [])][:8]
        except (ValueError, AttributeError):
            # An error page from in front of the API (a gateway, maintenance), not the API's JSON.
            raise Failure('WORKER_UPLOAD_FAILED: HTTP ' + str(error.code) + ' ' + short(raw)) from None
        detail = '; required permission: ' + permission(path, method) if error.code in (401, 403) else ''
        raise Failure('WORKER_UPLOAD_FAILED: HTTP ' + str(error.code) + ' error_codes=' + json.dumps(codes) + detail) from None
    try:
        value = json.loads(raw)
    except ValueError:
        raise Failure('WORKER_UPLOAD_FAILED: not JSON: ' + short(raw)) from None
    if value.get('success') is not True:
        raise Failure('WORKER_UPLOAD_FAILED')
    return value['result']


def deploy(client, script, versions):
    """Traffic split [(version, percentage)] of a Worker (Workers deployments API)."""
    result(client, 'POST', script_path(client, script) + '/deployments',
           {'strategy': 'percentage', 'versions': [{'version_id': version, 'percentage': share} for version, share in versions]})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def probe(method, url, headers):
    """(status, X-Edge-Version) of one request; 0 when nothing answered."""
    request = urllib.request.Request(url, method=method, headers=headers, data=b'' if method == 'POST' else None)
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            return response.status, response.headers.get('x-edge-version')
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get('x-edge-version')
    except (urllib.error.URLError, OSError):
        return 0, None


def smoke(script, version):
    """SMOKE[script] on the real hosts, each answered by `version` (its X-Edge-Version) with the expected
    status, retried while deployments reach the location (a few seconds). version None: the status
    alone (a version older than this tool stamps nothing)."""
    headers = {'User-Agent': 'edge-lb-smoke', 'X-Edge-Smoke': '1'}
    if version:
        headers['Cloudflare-Workers-Version-Overrides'] = script + '="' + version + '"'
    for method, url, status in SMOKE[script]:
        deadline = time.monotonic() + SMOKE_SECONDS
        while True:
            got, answered = probe(method, url, headers)
            if got == status and (version is None or answered == version):
                break
            if time.monotonic() >= deadline:
                raise Failure('EDGE_SMOKE_FAILED:' + script + ':' + method + ' ' + url + ': HTTP ' + str(got) + ', version ' +
                              (answered or 'none') + ' (wanted ' + str(status) + ', ' + (version or 'any') + ')')
            time.sleep(2)


def deliver(client, script, metadata, files, state, routed, direct=False):
    """One Worker's upload. Routed: a version at 0% beside the serving one, smoke-checked through the
    version override, then all traffic (or back to the old one). Unrouted: straight to all traffic.
    direct: if Cloudflare refuses the two-version deployment, all traffic at once, then checked,
    and the previous version back at once if the check fails."""
    path = script_path(client, script)
    previous = state and state['version']
    if state is None or 'migrations' in metadata:
        # The Versions API takes no Durable Object migration: a new Worker or a migration goes out whole, at once.
        send_worker(client, 'PUT', path, metadata, files)
        version = deployed(client, script)['version']
        if routed:
            smoke(script, version)
        return {'version': version, 'previous': previous, 'via': 'put'}
    new = send_worker(client, 'POST', path + '/versions', metadata, files)['id']
    if not routed:
        deploy(client, script, [(new, 100)])
        return {'version': new, 'previous': previous, 'via': 'versions'}
    try:
        deploy(client, script, [(previous, 100), (new, SMOKE_PERCENT)])
    except Failure as error:
        if not direct:
            raise Failure('EDGE_SMOKE_DEPLOYMENT_REFUSED:' + script + ': ' + str(error) + ' (SMOKE_PERCENT ' + str(SMOKE_PERCENT) +
                          '; the API reference lists 0.01 as the least share). Nothing changed. To deliver it without the 0% stage: '
                          'run the edge-lb workflow (workflow_dispatch) on main with operation=apply worker=' + script + ' direct=true '
                          '(all traffic at once, then checked; the previous version back at once if the check fails)') from None
        deploy(client, script, [(new, 100)])
        try:
            smoke(script, new)
        except Failure:
            deploy(client, script, [(previous, 100)])
            raise
        return {'version': new, 'previous': previous, 'via': 'direct'}
    try:
        smoke(script, new)
    except Failure:
        deploy(client, script, [(previous, 100)])
        raise
    deploy(client, script, [(new, 100)])
    return {'version': new, 'previous': previous, 'via': 'versions'}


def run(client, operation, worker=None, force=False, strict=False, steady=False, direct=False):
    """survey: what apply would do. apply: deliver each Worker whose contents changed, move routes to
    their Worker; with `worker`, only that Worker and its hosts; `steady` (push to main): only
    changed Workers that already serve, anything a rollout does (Worker, route, secret, migration,
    cron, queue) fails instead."""
    edge = plan()
    if (WORKER / 'config.mjs').read_text() != rendered():
        raise Failure('EDGE_CONFIG_STALE: run --operation render and commit')
    sites = edge['worker']['sites']
    wanted = routes(edge)
    zone_ids = zones(client, set(wanted))
    for host, site in sites.items():
        if not (host == site['zone'] or host.endswith('.' + site['zone'])):
            raise Failure('EDGE_ZONE_POLICY:' + host)
    account = '/accounts/' + client.account
    scripts = {s['id']: s for s in result(client, 'GET', account + '/workers/scripts')}
    queue = next((q for q in result(client, 'GET', account + '/queues') if q.get('queue_name') == QUEUE), None)
    consumer = bool(queue) and any(c.get('script') == SCRIPT or c.get('script_name') == SCRIPT
                                   for c in result(client, 'GET', account + '/queues/' + queue['queue_id'] + '/consumers'))
    live_zones = list(zones(client).values())
    held = holders(client, zone_ids, wanted)
    workers = {}
    for script in WORKERS:
        exists, path = script in scripts, script_path(client, script)
        metadata = bindings(edge, scripts.get(script, {}).get('migration_tag'), live_zones, script)
        files = parts(edge, script)
        content = digest(metadata, files)
        state = deployed(client, script) if exists else None
        metadata['bindings'].append({'type': 'plain_text', 'name': DIGEST, 'text': content})
        secrets = {s['name'] for s in result(client, 'GET', path + '/secrets')} if exists else set()
        workers[script] = {
            'metadata': metadata, 'files': files, 'state': state,
            'changed': (force and script == worker) or state is None or state['split'] or state['digest'] != content
            or state['source'] != 'api' or 'migrations' in metadata,
            'missing': sorted(set(SECRETS[script] if script != SCRIPT or edge['leased'] else ()) - secrets),
            'crons': [s['cron'] for s in result(client, 'GET', path + '/schedules')['schedules']] if exists else None,
            'want_crons': [CRON] if script == LIVE_SCRIPT or (script == SCRIPT and edge['leased']) else [],
            # A new Worker gets its settings from the next apply.
            'observability': result(client, 'GET', path + '/script-settings').get('observability') if exists and script in OBSERVABILITY else None}
    every_change, moved = route_changes(client, zone_ids, wanted)
    uploads = [s for s in WORKERS if workers[s]['changed']]
    own = {pattern[:-2] for zone in wanted.values() for pattern, script in zone.items() if script == worker and pattern.count('/') == 1}

    def scoped(changes):
        # --worker: the routes it gets, and every route on a host that is wholly its own.
        return changes if not worker else [c for c in changes if c[2].get('script') == worker or c[2]['pattern'].split('/', 1)[0] in own]

    route_plan = scoped(every_change)
    if worker:
        uploads = [worker] if worker in uploads else []
    crons = {s: w['want_crons'] for s, w in workers.items() if (w['crons'] or []) != w['want_crons'] and worker in (None, s)}
    settings = {s: {'observability': OBSERVABILITY[s]} for s in OBSERVABILITY
                if s in scripts and lacks(workers[s]['observability'], OBSERVABILITY[s]) and worker in (None, s)}
    summary = {'operation': operation, 'worker': worker, 'nodes': edge['worker']['nodes'],
               'sites': {host: owner(site) for host, site in sites.items()}, 'uploads': uploads,
               'route_changes': [[method, body['pattern'], previous] for method, _, body, previous in route_plan],
               'deployed': {s: w['state'] and {'version': w['state']['version'], 'source': w['state']['source'], 'split': w['state']['split'],
                                               'changed': w['changed']} for s, w in workers.items()},
               'missing_secrets': {s: w['missing'] for s, w in workers.items() if w['missing']},
               'schedule_changes': crons, 'settings_changes': settings, 'queue': bool(queue), 'queue_consumer': consumer}
    setup = edge['leased'] and worker in (None, SCRIPT) and not (queue and consumer)
    if strict:
        drift = {key: summary[key] for key in ('uploads', 'route_changes', 'missing_secrets', 'schedule_changes', 'settings_changes') if summary[key]}
        split = [s for s, w in workers.items() if w['state'] and w['state']['split']]
        if split:
            drift['split'] = split
        if setup:
            drift['queue'] = QUEUE
        if drift:
            raise Failure('EDGE_DRIFT: ' + json.dumps(drift, sort_keys=True))
    if operation != 'apply':
        return summary
    giving = [c[2]['pattern'] for c in every_change if c[3] == worker and c[0] == 'PUT' and c[2]['script'] != worker and c not in route_plan]
    if worker in uploads and giving:
        raise Failure('EDGE_ROUTES_STILL_ON:' + worker + ':' + ','.join(giving) + ': apply the Workers that take them first')
    if steady:
        # (Worker whose rollout step does it, what): a route belongs to the step of its host's Worker.
        host_owner = {pattern[:-2]: s for zone in wanted.values() for pattern, s in zone.items() if pattern.count('/') == 1}
        needs = [(host_owner.get(c[2]['pattern'].split('/', 1)[0], c[2].get('script')), 'route ' + c[2]['pattern']) for c in route_plan] + [
            (s, 'new Worker ' + s) for s in WORKERS if s not in scripts] + [
            (s, 'secrets ' + s + ':' + ','.join(w['missing'])) for s, w in workers.items() if w['missing']] + [
            (s, 'migration ' + s) for s in uploads if s in scripts and 'migrations' in workers[s]['metadata']] + [
            (s, 'unrouted ' + s) for s in uploads if s in scripts and s not in held] + [
            (s, 'schedules ' + s) for s in crons] + ([(SCRIPT, 'queue ' + QUEUE)] if setup else [])
        if needs:
            step = next(s for s in WORKERS if s in {who for who, _ in needs})
            dispatch = 'run the edge-lb workflow (workflow_dispatch) on main with operation=apply worker=' + step
            missing = ','.join(workers[step]['missing'])
            if missing and step in scripts:
                dispatch = 'set these secrets on ' + step + ' in the dashboard: ' + missing + '; then ' + dispatch
            elif missing:
                dispatch += '; it stops at EDGE_SECRETS_MISSING until these secrets are set on ' + step + ' in the dashboard: ' + missing + '; then run it again'
            raise Failure('EDGE_NEEDS_ROLLOUT: ' + '; '.join(what for _, what in needs) + '. Next: ' + dispatch + '.')
    if not (uploads or route_plan or crons or settings or setup):
        return summary
    # A Worker that exists gets no new version while a secret it needs is missing (a new one must exist first).
    missing = [s + ':' + ','.join(workers[s]['missing']) for s in uploads if s in scripts and workers[s]['missing']]
    if missing:
        raise Failure('EDGE_SECRETS_MISSING:' + ';'.join(missing) + ' (set them on the Worker, then apply again; nothing changed)')
    if setup and not queue:
        queue = result(client, 'POST', account + '/queues', {'queue_name': QUEUE})
    delivered = {}
    for script in uploads:
        if script not in moved:
            delivered[script] = deliver(client, script, workers[script]['metadata'], workers[script]['files'], workers[script]['state'], script in held, direct)
    gaining = list(dict.fromkeys(c[2]['script'] for c in route_plan if c[0] != 'DELETE'))
    missing = [s + ':' + ','.join(workers[s]['missing']) for s in gaining if workers[s]['missing']]
    if missing:
        raise Failure('EDGE_SECRETS_MISSING:' + ';'.join(missing) + ' (set them on the Worker, then apply again; no route moved)')
    applied = []
    try:
        for method, path, body, previous in route_plan:
            client.request(method, path, None if method == 'DELETE' else body)
            applied.append((method, path, body, previous))
        if scoped(route_changes(client, zone_ids, wanted)[0]):
            raise Failure('EDGE_VERIFY_FAILED')
        # Each Worker that took a route answers it; one delivered below is checked by its delivery.
        for script in gaining:
            if not (script in uploads and script in moved):
                state = workers[script]['state']
                smoke(script, delivered[script]['version'] if script in delivered else state['version'] if state and state['digest'] else None)
    except Failure as error:
        failed = revert(client, applied)
        raise Failure(str(error) + ('; routes NOT restored: ' + ', '.join(failed) if failed else '; routes restored')) from None
    # The Workers that gave routes away go last: until then they still served those hosts.
    after = holders(client, zone_ids, wanted)
    for script in uploads:
        if script in moved:
            delivered[script] = deliver(client, script, workers[script]['metadata'], workers[script]['files'], workers[script]['state'], script in after, direct)
    if setup and not consumer:
        result(client, 'POST', account + '/queues/' + queue['queue_id'] + '/consumers',
               {'script_name': SCRIPT, 'type': 'worker', 'settings': {'batch_size': 10, 'max_retries': 100, 'max_wait_time_ms': 5000}})
    for script, want in crons.items():
        result(client, 'PUT', script_path(client, script) + '/schedules', [{'cron': cron} for cron in want])
    for script, want in settings.items():
        result(client, 'PATCH', script_path(client, script) + '/script-settings', want)
    summary.update(delivered=delivered, routes_applied=[[method, body['pattern'], previous] for method, _, body, previous in applied])
    return summary


def rollback(client, script, version=None):
    """All of `script`'s traffic back to `version` (default: the one it served before), then the hosts checked."""
    deployments = result(client, 'GET', script_path(client, script) + '/deployments')['deployments']
    serving = deployments[0]['versions'] if deployments else []
    if len(serving) != 1:
        raise Failure('EDGE_SPLIT_DEPLOYMENT:' + script + ': its deployment serves ' + str(len(serving)) + ' versions')
    current = serving[0]['version_id']
    target = version or next((d['versions'][0]['version_id'] for d in deployments[1:]
                              if len(d['versions']) == 1 and d['versions'][0]['version_id'] != current), None)
    if not target:
        raise Failure('EDGE_NO_PREVIOUS_VERSION:' + script)
    deploy(client, script, [(target, 100)])
    # By status: an older version may predate the X-Edge-Version stamp.
    smoke(script, None)
    return {'operation': 'rollback', 'worker': script, 'from': current, 'to': target,
            'note': 'main still holds what was rolled back: revert it before the next push to main, or that push delivers it again'}


def unroute(client, script):
    """Every host of `script` back on edge-lb, then their check. Only while edge-lb serves its version from
    before the split (one Worker for every host): its bindings have LIVE_ZONES and no DEPLOY_DIGEST,
    which every split edge-lb version has. A later edge-lb would pass those hosts by (no Worker)."""
    wanted = routes(plan())
    zone_ids = zones(client, set(wanted))
    path = script_path(client, SCRIPT)
    serving = result(client, 'GET', path + '/deployments')['deployments'][0]['versions']
    version = serving[0]['version_id'] if len(serving) == 1 else 'two versions at once'
    found = result(client, 'GET', path + '/versions/' + version).get('resources', {}).get('bindings') if len(serving) == 1 else None
    names = {binding.get('name') for binding in found} if isinstance(found, list) else set()
    if 'LIVE_ZONES' not in names or DIGEST in names:
        raise Failure('EDGE_UNROUTE_REFUSED: edge-lb serves ' + version + ', not its version from before the split, so it would not serve ' +
                      script + "'s hosts. Return edge-lb to that version first (operation=rollback worker=edge-lb, with its version id if it "
                      "is not the one before), or fix " + script + ' and run operation=apply worker=' + script)
    changes = []
    for zone, patterns in wanted.items():
        listing = '/zones/' + zone_ids[zone] + '/workers/routes'
        changes += [('PUT', listing + '/' + route['id'], {'pattern': route['pattern'], 'request_limit_fail_open': True, 'script': SCRIPT}, script)
                    for route in inventory_list(client.get(listing)) if route.get('script') == script and patterns.get(route['pattern']) == script]
    if not changes:
        raise Failure('EDGE_NOTHING_TO_UNROUTE:' + script + ' holds none of its routes')
    applied = []
    try:
        for change in changes:
            client.request('PUT', change[1], change[2])
            applied.append(change)
        # By status: edge-lb's version from before the split stamps nothing.
        smoke(script, None)
    except Failure as error:
        failed = revert(client, applied)
        raise Failure(str(error) + ('; routes NOT restored: ' + ', '.join(failed) if failed else '; routes restored')) from None
    return {'operation': 'unroute', 'worker': script, 'edge_lb_version': version, 'routes': [change[2]['pattern'] for change in changes],
            'note': 'a push to main or apply moves them again: fix ' + script + ', then run operation=apply worker=' + script}


def offline(base):
    """Which Workers a change uploads, from two checkouts alone (no Cloudflare): each Worker's digest
    here and at `base`. Zone ids (LIVE_ZONES) and migrations are left out: apply sees those."""
    def of(root):
        try:
            edge = plan(root)
        except Exception:  # an older or broken checkout: every Worker counts as changed
            return {}
        found = {}
        for script in WORKERS:
            try:
                found[script] = digest(bindings(edge, None, (), script), parts(edge, script, root / 'cloudflare' / 'edge-lb'))
            except OSError:
                pass
        return found
    here, before = of(ROOT), of(Path(base))
    return {'operation': 'plan', 'uploads': [s for s in WORKERS if s not in here or here[s] != before.get(s)], 'digests': here}


def stats(client):
    """Last hour per node and outcome from Analytics Engine (needs Account Analytics Read)."""
    query = ('SELECT blob2 AS node, blob4 AS outcome, SUM(_sample_interval) AS requests, '
             'SUM(IF(double1 >= 500 OR double1 = 0, _sample_interval, 0)) AS errors, '
             'quantileExactWeighted(0.95)(double2, _sample_interval) AS p95_ms '
             "FROM " + DATASET + " WHERE timestamp > NOW() - INTERVAL '1' HOUR GROUP BY node, outcome ORDER BY node, outcome FORMAT JSON")
    request = urllib.request.Request('https://api.cloudflare.com/client/v4/accounts/' + client.account + '/analytics_engine/sql',
                                     data=query.encode(), method='POST', headers={'Authorization': 'Bearer ' + client.token})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read(1 << 20))['data']
    except urllib.error.HTTPError as error:
        raise Failure('EDGE_STATS_FAILED: HTTP ' + str(error.code)) from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--operation', choices=('render', 'plan', 'survey', 'apply', 'rollback', 'unroute', 'stats'), required=True)
    parser.add_argument('--worker', choices=tuple(WORKERS),
                        help='apply: only this Worker and its hosts; rollback: which Worker; unroute: whose hosts go back to edge-lb')
    parser.add_argument('--version', help='rollback: this version id (default: the one it served before)')
    parser.add_argument('--force', action='store_true', help='apply --worker: deliver it even when unchanged')
    parser.add_argument('--strict', action='store_true', help='survey: fail on any drift')
    parser.add_argument('--steady', action='store_true', help='apply: only changed Workers that already serve; anything else fails')
    parser.add_argument('--direct', action='store_true',
                        help='apply --worker: if Cloudflare refuses the 0%% stage, all traffic at once, checked, the previous version back on failure')
    parser.add_argument('--base', type=Path, help='plan: the checkout to compare with (no Cloudflare access)')
    args = parser.parse_args()
    operation = args.operation
    if ((args.worker and operation not in ('apply', 'rollback', 'unroute')) or (operation in ('rollback', 'unroute') and not args.worker)
            or (operation == 'unroute' and args.worker == SCRIPT)
            or (args.version and operation != 'rollback') or (args.force and not (operation == 'apply' and args.worker))
            or (args.direct and not (operation == 'apply' and args.worker))
            or (args.strict and operation != 'survey') or (args.steady and (operation != 'apply' or args.worker))
            or ((args.base is None) == (operation == 'plan'))):
        parser.error('these options do not go with --operation ' + operation)
    if args.version and not re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', args.version):
        parser.error('--version takes a version id')
    if operation == 'render':
        (WORKER / 'config.mjs').write_text(rendered())
        return
    if operation == 'plan':
        print(json.dumps(offline(args.base), sort_keys=True))
        return
    client = Client()
    if operation == 'stats':
        value = stats(client)
    elif operation == 'rollback':
        value = rollback(client, args.worker, args.version)
    elif operation == 'unroute':
        value = unroute(client, args.worker)
    else:
        value = run(client, operation, args.worker, args.force, args.strict, args.steady, args.direct)
    print(json.dumps(value, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (Failure, CoreFailure, KeyError, TypeError, AttributeError) as error:
        print(str(error) if isinstance(error, (Failure, CoreFailure)) else 'CLOUDFLARE_INVENTORY_POLICY', file=sys.stderr)
        sys.exit(1)
