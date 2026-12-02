"""platform/postgres: the image tag follows the Dockerfile, so a merged base or Patroni bump builds a new image.

Needs Ansible (the interpreter ansible-playbook runs on); skipped elsewhere.
"""
from pathlib import Path
import tempfile
import unittest

try:
    import yaml
    from ansible.errors import AnsibleError
    from ansible.parsing.dataloader import DataLoader
    from ansible.plugins.loader import init_plugin_loader
    from ansible.template import Templar, trust_as_template
    init_plugin_loader()  # as ansible-playbook does, so lookup('ansible.builtin.file') resolves
    SKIP = None
except ImportError as err:
    SKIP = f'Ansible or PyYAML not importable: {err}'

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'platform/postgres/compose.yml.j2'
# One database node, enough for the postgres role's render of compose.yml.j2.
NODE = {'edge_id': 'n1', 'inventory_hostname': 'n1', 'postgres_mesh': {'n1': '10.9.0.1'}, 'postgres_nodes': ['n1'],
        'postgres_etcd_nodes': ['n1'], 'hostvars': {'n1': {'edge_id': 'n1'}}}


def postgres_image(platform_src):
    templar = Templar(loader=DataLoader(), variables={**NODE, 'platform_src': str(platform_src)})
    return yaml.safe_load(templar.template(trust_as_template(TEMPLATE.read_text())))['services']['postgres']['image']


def with_dockerfile(text):
    platform = tempfile.TemporaryDirectory()
    (Path(platform.name) / 'postgres').mkdir()
    (Path(platform.name) / 'postgres/Dockerfile').write_text(text)
    return platform


@unittest.skipIf(SKIP, SKIP)
class PostgresImageTag(unittest.TestCase):
    def render(self, text):
        with with_dockerfile(text) as platform:
            return postgres_image(platform)

    def test_tag_names_the_dockerfile_versions(self):
        digest = 'sha256:' + '0' * 64
        # Today's versions render today's tag, so the first deploy of this template restarts nothing.
        self.assertEqual(self.render(f'FROM postgres:17.12-bookworm@{digest}\nARG PATRONI_VERSION=4.1.5-3.pgdg12+1\n'),
                         'platform-postgres:17.12-patroni4.1.5-3')
        self.assertEqual(self.render(f'FROM postgres:17.13-bookworm@{digest}\nARG PATRONI_VERSION=4.1.6-1.pgdg12+1\n'),
                         'platform-postgres:17.13-patroni4.1.6-1')

    def test_an_unrecognised_dockerfile_fails_the_render(self):
        with self.assertRaises(AnsibleError):
            self.render('FROM postgres:17.12-bookworm\nRUN apt-get install -y patroni\n')

    def test_the_repository_dockerfile_renders_a_valid_docker_tag(self):
        self.assertRegex(postgres_image(ROOT / 'platform'), r'^platform-postgres:[0-9]+[.][0-9]+-patroni[A-Za-z0-9_.-]+$')


if __name__ == '__main__':
    unittest.main()
