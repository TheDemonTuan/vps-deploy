import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
from core import Failure, command, digest, docker, fsync_dir, parse_yaml, require, trusted_path


def dynamic(profile):
    traefik = profile['host_registration']['traefik']
    edge = json.loads(docker('container', 'inspect', traefik['container']))[0]
    require(edge['State']['Running'], 'TRAEFIK_STOPPED')
    target = traefik['mount']
    mounts = edge['Mounts']
    matches = [m for m in mounts if m['Destination'] == target]
    require(len(matches) == 1 and matches[0]['Type'] == 'bind' and not any(m['Destination'].startswith(target + '/') for m in mounts), 'TRAEFIK_MOUNT')
    directory = trusted_path(Path(traefik['dynamic_dir']), directory=True)
    require(str(directory) == matches[0]['Source'] and os.access(directory, os.R_OK | os.W_OK), 'TRAEFIK_MOUNT')
    require(traefik['container'] in docker('network', 'inspect', profile['edge_network'], '--format', '{{range .Containers}}{{println .Name}}{{end}}').splitlines(), 'TRAEFIK_NETWORK')
    return directory


def checked_file(path, managed=False):
    trusted_path(path)
    mode = path.stat().st_mode & 0o777
    require(mode == 0o644 if managed else bool(mode & 0o044), 'ROUTE_UNREADABLE')
    return path.read_bytes()


def route_state(raw, profile):
    obj = parse_yaml(raw)
    app = profile['app']
    header_name = profile['registration']['route']['generation_header']
    try:
        service = obj['http']['services'][app + '-service']['loadBalancer']
        urls = service['servers']
        header = obj['http']['middlewares'][app + '-route-generation']['headers']['customResponseHeaders'][header_name]
        require(type(urls) is list and len(urls) == 1 and type(urls[0]) is dict and set(urls[0]) == {'url'}, 'ROUTE_SHAPE')
        url = urls[0]['url']
        strategy = profile['registration']['manifest'].get('strategy', 'blue-green')
        require(strategy == 'blue-green', 'ROUTE_SHAPE')
        expected = rf'http://{re.escape(app)}-(blue|green):{profile["registration"]["manifest"]["runtime"]["port"]}'
        found = re.fullmatch(expected, url) if type(url) is str else None
        require(found is not None and type(header) is str and re.fullmatch('[0-9a-f]{32}', header), 'ROUTE_SHAPE')
        return found.group(1), header
    except (KeyError, TypeError):
        raise Failure('ROUTE_SHAPE') from None

def route_files(directory):
    files = {}
    for path in directory.rglob('*'):
        require(not path.is_symlink(), 'ROUTE_SYMLINK')
        if path.is_dir() or path.suffix.lower() not in ('.yml', '.yaml', '.toml'):
            continue
        files[path] = checked_file(path)
    return files


def preflight(directory, profile, release_root=None):
    trusted_path(directory, directory=True)
    target = directory / profile['route_name']
    files = route_files(directory)
    require(target in files, 'ROUTE_FILE')
    raw = checked_file(target, managed=True)
    slot, generation = route_state(raw, profile)
    observed = parse_yaml(raw)['http']
    expected = parse_yaml(render(profile, slot, generation, release_root=release_root))['http']
    require(observed == expected, 'ROUTE_SECURITY_SHAPE')
    owned = {name for category in ('routers', 'services', 'middlewares') for name in expected.get(category, {})}
    shared_middlewares = set()
    hashes = {}
    for path, content in files.items():
        if path == target:
            continue
        if path.suffix.lower() in ('.yml', '.yaml'):
            parsed = parse_yaml(content)
            http = parsed.get('http', {}) if type(parsed) is dict else {}
            require(type(http) is dict, 'ROUTE_SHAPE')
            for category in ('routers', 'services', 'middlewares'):
                definitions = http.get(category, {})
                require(type(definitions) is dict, 'ROUTE_SHAPE')
                require(not owned.intersection(definitions), 'ROUTE_COLLISION')
            shared_middlewares.update(name for name, definition in http.get('middlewares', {}).items() if type(definition) is dict and definition)
        else:
            require(not any(re.search(rb'(?<![A-Za-z0-9_-])' + re.escape(name.encode()) + rb'(?![A-Za-z0-9_-])', content) for name in owned), 'ROUTE_COLLISION')
        hashes[str(path)] = digest(content)
    require(set(profile['registration']['route']['required_middlewares']) <= shared_middlewares, 'MIDDLEWARE_MISSING')
    mount = profile['host_registration']['traefik']['mount']
    traefik_container = profile['host_registration']['traefik']['container']
    for path, content in files.items():
        relative = path.relative_to(directory).as_posix()
        require(docker('exec', traefik_container, 'cat', mount + '/' + relative).encode() == content, 'TRAEFIK_UNREADABLE')
    return target, raw, hashes


def edge_node(profile):
    """This node's id at the edge load balancer, or None; public probes send it as X-Edge-Node."""
    return profile.get('host_registration', {}).get('edge', {}).get('id')


def probe(profile, attempts=3):
    """This node's slot and route generation through the public edge. A failed probe (a dropped DNS
    lookup: n6's first resolvers lost 1 in 70) is retried 1 s apart before PUBLIC_HEALTH."""
    strategy = profile['registration']['manifest']['strategy']
    require(strategy == 'blue-green', 'STRATEGY_MISMATCH')
    trust = {'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C'}
    if profile.get('fixture_ci'):
        trust['CURL_CA_BUNDLE'] = profile['ca_bundle']
    node = edge_node(profile)
    for attempt in range(attempts):
        if attempt:
            time.sleep(1)
        try:
            line = command('/usr/bin/bash', str(Path(__file__).with_name('traefik.sh')), 'probe', profile['api_host'], profile['registration']['manifest']['health']['path'], profile['registration']['route']['generation_header'], *([node] if node else []), timeout=8, env=trust)
            slot, generation = line.strip().split()
            if slot in ('blue', 'green') and re.fullmatch('[0-9a-f]{32}', generation):
                return slot, generation
        except (Failure, ValueError, subprocess.TimeoutExpired):
            pass
    raise Failure('PUBLIC_HEALTH')


METRICS = 'http://127.0.0.1:18082/metrics'
SAMPLES = 3


def metrics():
    """Traefik's Prometheus text on the node's loopback (platform/edge/traefik.yml)."""
    import urllib.request
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(METRICS, timeout=2) as response:
        return response.read(16 << 20).decode('utf-8', 'replace')


def verify(profile):
    """Read-only evidence for the promotion gate: this node's request and 5xx counters for the app's
    service (None when unreadable), then SAMPLES pinned, uncached GETs per verify path as [code, ms];
    code 0 is a timeout or a refused connection. Without registry verify paths: the health path."""
    service = profile['app'] + '-service@file'
    try:
        counters = {'requests': 0, 'errors': 0}
        for line in metrics().splitlines():
            found = re.fullmatch(r'traefik_service_requests_total\{([^}]*)\} ([0-9.eE+]+)', line.strip())
            labels = dict(re.findall(r'(\w+)="([^"]*)"', found.group(1))) if found else {}
            if labels.get('service') == service:
                count = int(float(found.group(2)))
                counters['requests'] += count
                counters['errors'] += count if re.fullmatch(r'5[0-9][0-9]', labels.get('code', '')) else 0
    except (OSError, ValueError):
        counters = None
    check = profile['registration'].get('verify', {})
    host = check.get('host', profile['api_host'])
    trust = {'PATH': '/usr/bin:/bin', 'HOME': '/root', 'LANG': 'C'}
    if profile.get('fixture_ci'):
        trust['CURL_CA_BUNDLE'] = profile['ca_bundle']
    node = edge_node(profile)
    samples = {}
    for path in check.get('paths', [profile['registration']['manifest']['health']['path']]):
        samples[path] = []
        for _ in range(SAMPLES):
            try:
                code, seconds = command('/usr/bin/curl', '--silent', '--output', '/dev/null', '--write-out', '%{http_code} %{time_total}',
                                        '--connect-timeout', '2', '--max-time', '5', '-H', 'Cache-Control: no-cache', '-H', 'Pragma: no-cache',
                                        *(['-H', 'X-Edge-Node: ' + node] if node else []), 'https://' + host + path,
                                        env=trust, timeout=8, check=False).split()
                samples[path].append([int(code), round(float(seconds) * 1000)])
            except (subprocess.TimeoutExpired, ValueError):
                samples[path].append([0, 8000])
    return {'samples': samples, 'counters': counters}


def ack(profile, expected, timeout=30):
    deadline = time.monotonic() + timeout
    consecutive = 0
    while time.monotonic() < deadline:
        try:
            # One attempt per round: this loop is the retry, against its own deadline.
            consecutive = consecutive + 1 if probe(profile, attempts=1) == expected else 0
            if consecutive == 2:
                return
        except Failure:
            consecutive = 0
        time.sleep(1)
    raise Failure('ROUTE_ACK_TIMEOUT')


def render(profile, slot, generation, release_root=None):
    if release_root is not None:
        adapter = Path(release_root) / 'apps' / profile['app'] / 'adapter.sh'
    else:
        adapter = Path('/opt/vps-deploy/releases') / profile['platform_ref'] / 'apps' / profile['app'] / 'adapter.sh'
    trusted_path(adapter)
    raw = command('/usr/bin/bash', str(adapter), slot, generation, profile['dashboard_host'], profile['dashboard_alias_host'], profile['api_host']).encode()
    require(route_state(raw, profile) == (slot, generation), 'ROUTE_SHAPE')
    return raw


def publish(path, raw, before):
    import tempfile
    require(digest(checked_file(path, managed=True)) == before, 'ROUTE_CAS')
    expected_context = command('/usr/bin/stat', '-c', '%C', str(path), check=False).strip()
    fd, name = tempfile.mkstemp(prefix='.vps-deploy-', suffix='.tmp', dir=str(path.parent))
    try:
        owner = path.stat()
        os.fchown(fd, owner.st_uid, owner.st_gid)
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if expected_context and expected_context != '?':
            if command('/usr/bin/stat', '-c', '%C', name, check=False).strip() != expected_context:
                command('/usr/bin/chcon', '--reference=' + str(path), name)
            require(command('/usr/bin/stat', '-c', '%C', name, check=False).strip() == expected_context, 'ROUTE_CONTEXT')
        require(digest(checked_file(path, managed=True)) == before, 'ROUTE_CAS')
        os.replace(name, path)
        fsync_dir(path.parent)
        require(path.stat().st_mode & 0o777 == 0o644 and path.stat().st_uid == owner.st_uid and path.stat().st_gid == owner.st_gid and checked_file(path, managed=True) == raw, 'ROUTE_PUBLISH')
    finally:
        if os.path.exists(name):
            os.unlink(name)


def unchanged(hashes, directory, own_route_name):
    current = route_files(directory)
    current.pop(directory / own_route_name, None)
    require({str(path): digest(raw) for path, raw in current.items()} == hashes, 'SHARED_ROUTE_CHANGED')
if __name__ == '__main__':
    import sys
    if len(sys.argv) != 5 or sys.argv[1] != 'publish' or os.geteuid() != 0:
        sys.exit(2)
    try:
        path, source, previous = sys.argv[2:]
        require(Path(path).is_absolute() and Path(source).is_absolute() and re.fullmatch('[0-9a-f]{64}', previous), 'ROUTE_ARGUMENT')
        trusted_path(Path(source))
        require(stat.S_IMODE(Path(source).stat().st_mode) == 0o600, 'ROUTE_CANDIDATE_POLICY')
        publish(Path(path), Path(source).read_bytes(), previous)
    except (Failure, OSError):
        sys.exit(1)
