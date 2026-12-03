"""platform/edge: two cloudflared connectors run the node's tunnel, and both are trusted wherever one is.

A list that names only the first connector answers the second's requests 403 (Traefik's
tunnel-only), or takes its address for the visitor (the bouncer, CLIProxyAPI's sign-in bans),
and CrowdSec's parser would whitelist every request it brings: never banned.
"""
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
BOTH = '172.31.250.2/31'
TRUST_LISTS = ['platform/edge/dynamic/middlewares.yml', 'platform/edge/traefik.yml',
               'platform/edge/dynamic/crowdsec.yml', 'platform/cliproxyapi/config.yaml.j2']
PARSER = 'platform/crowdsec/config/parsers/s02-enrich/00-cloudflare-source.yaml'


def edge_services():
    # Rendered without app networks: the template's only Jinja is those two loops.
    text = re.sub(r'\{% for .*?\{% endfor %\}\n', '', (ROOT / 'platform/edge/compose.yml.j2').read_text(), flags=re.S)
    return yaml.safe_load(text)['services']


def connectors():
    services = edge_services()
    return {name: s for name, s in services.items() if s['image'].startswith('cloudflare/cloudflared:')}


class TunnelConnectors(unittest.TestCase):
    def test_every_trust_list_covers_both_connectors(self):
        for path in TRUST_LISTS:
            with self.subTest(path):
                text = (ROOT / path).read_text()
                self.assertIn(BOTH, text)
                self.assertNotIn('172.31.250.2/32', text)
        parser = (ROOT / PARSER).read_text()
        for ip in ('172.31.250.2', '172.31.250.3'):
            self.assertIn(f"startsWith '{ip}:'", parser)

    def test_two_connectors_alike_but_address_protocol_and_metrics_port(self):
        found = connectors()
        self.assertEqual(sorted(found), ['cloudflared', 'cloudflared-b'])
        a, b = found['cloudflared'], found['cloudflared-b']
        self.assertEqual([s['networks']['edge-cf-ingress']['ipv4_address'] for s in (a, b)],
                         ['172.31.250.2', '172.31.250.3'])
        self.assertEqual([s['ports'] for s in (a, b)], [['127.0.0.1:18083:20241'], ['127.0.0.1:18084:20241']])
        self.assertIn('--metrics 0.0.0.0:20241', a['command'])
        self.assertNotIn('--protocol', a['command'])
        self.assertEqual(b['command'].replace('--protocol http2 ', ''), a['command'])
        self.assertEqual(b['networks']['edge-egress'], a['networks']['edge-egress'])
        self.assertNotEqual(a['container_name'], b['container_name'])
        # One image pin, one hardening, one healthcheck: B is A with its own address.
        same = lambda s: {k: v for k, v in s.items() if k not in ('container_name', 'command', 'networks', 'ports')}
        self.assertEqual(same(b), same(a))
        self.assertTrue(a['read_only'] and a['cap_drop'] == ['ALL'] and a['healthcheck']['test'])

    def test_connector_addresses_are_free_in_the_ingress_subnet(self):
        nets = yaml.safe_load((ROOT / 'ansible/group_vars/edge.yml').read_text())['edge_platform_networks']
        subnet = ip_network(next(n['subnet'] for n in nets if n['name'] == 'edge-cf-ingress'))
        used = [s['networks']['edge-cf-ingress']['ipv4_address'] for s in edge_services().values()
                if isinstance(s.get('networks'), dict) and (s['networks'].get('edge-cf-ingress') or {}).get('ipv4_address')]
        self.assertEqual(len(used), len(set(used)))
        for address in used:
            self.assertIn(ip_address(address), list(subnet.hosts())[1:])  # .1 is the bridge's gateway

    def test_vmagent_scrapes_each_connectors_metrics(self):
        published = sorted(port.rsplit(':', 1)[0] for s in connectors().values() for port in s['ports'])
        vmagent = yaml.safe_load((ROOT / 'platform/monitor/vmagent.yml').read_text())
        job = next(j for j in vmagent['scrape_configs'] if j['job_name'] == 'cloudflared')
        self.assertEqual(sorted(t for c in job['static_configs'] for t in c['targets']), published)
        panels = json.loads((ROOT / 'platform/monitor/grafana/dashboards/fleet.json').read_text())['panels']
        self.assertEqual(len({p['id'] for p in panels}), len(panels))
        self.assertTrue(any('cloudflared_tunnel_ha_connections' in t.get('expr', '') for p in panels for t in p.get('targets', [])))


if __name__ == '__main__':
    unittest.main()
