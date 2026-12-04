import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('mchub', str(ROOT / 'platform/hermes/mchub.py'))
mchub = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(mchub)

A, B, C, D, E = ('/media/' + c * 32 for c in 'abcde')
POST = {'slug': 'saitama', 'title': 'Saitama', 'category': 'datapack', 'beta': False, 'releases': [
    {'version': '3.2.0', 'date': '2026-12-04', 'beta': True, 'downloads': [
        {'label': 'Datapack', 'type': 'direct', 'target': 'datapack', 'mcVersion': '26.1 – 26.4', 'url': A + '/saitama-dp.zip', 'size': '1 MB', 'languages': ['en', 'vi']},
        {'label': 'Resource pack', 'type': 'direct', 'target': 'resourcepack', 'mcVersion': '26.1 – 26.4', 'url': B + '/saitama-rp.zip', 'size': '8 MB'},
        {'label': 'Bedrock', 'type': 'direct', 'target': 'addon', 'mcVersion': '26.3', 'url': C + '/saitama.mcaddon', 'size': '9 MB'},
        {'label': 'Datapack 1.21', 'type': 'direct', 'target': 'datapack', 'mcVersion': '1.21.2 – 1.21.10', 'url': D + '/saitama-121.zip', 'size': '1 MB'}]},
    {'version': '3.1.0', 'date': '2026-11-01', 'downloads': [
        {'label': 'Old', 'type': 'direct', 'mcVersion': '1.21.9', 'url': E + '/old.zip', 'size': '1 MB'},
        {'label': 'Modrinth', 'type': 'modrinth', 'target': 'datapack', 'mcVersion': '1.21.9', 'url': 'https://modrinth.com/x', 'size': ''}]}]}


def labels(files):
    return [f['label'] for f in files]


class Pick(unittest.TestCase):
    def test_saitama_320_beta_java_263_datapack_and_resource_pack(self):
        release, files = mchub.pick(POST, '3.2.0', '26.3', ['datapack', 'resource pack'])
        self.assertEqual(labels(files), ['Datapack', 'Resource pack'])
        self.assertTrue(release['beta'])

    def test_newest_release_is_the_default_even_in_beta(self):
        release, files = mchub.pick(POST, mc='26.3', targets=['bedrock'])
        self.assertEqual((release['version'], labels(files)), ('3.2.0', ['Bedrock']))

    def test_minecraft_ranges_compare_numerically(self):
        for version, spec in (('1.21.9', '1.21.2 – 1.21.10'), ('26.3.0', '26.3'), ('26.3', '26.1-26.4')):
            self.assertTrue(mchub.mc_in(version, spec), (version, spec))
        for version, spec in (('1.21.11', '1.21.2 – 1.21.10'), ('26.5', '26.1 – 26.4'), ('26.3', ''), ('26.3', 'Java 26.x')):
            self.assertFalse(mchub.mc_in(version, spec), (version, spec))

    def test_two_files_for_one_target_are_ambiguous_unless_all(self):
        with self.assertRaises(mchub.NoMatch) as caught:
            mchub.pick(POST, targets=['datapack'])
        self.assertEqual(len(caught.exception.rows), 4)
        _, files = mchub.pick(POST, targets=['datapack'], everything=True)
        self.assertEqual([f['url'] for f in files], [A + '/saitama-dp.zip', D + '/saitama-121.zip'])

    def test_several_files_without_a_target_are_ambiguous(self):
        with self.assertRaises(mchub.NoMatch):
            mchub.pick(POST, mc='26.3')

    def test_an_unknown_version_lists_the_versions(self):
        with self.assertRaises(mchub.NoMatch) as caught:
            mchub.pick(POST, '9.9')
        self.assertIn('3.2.0', str(caught.exception))
        self.assertIn('3.1.0', str(caught.exception))

    def test_empty_target_falls_back_to_the_post_category(self):
        with self.assertRaises(mchub.NoMatch):
            mchub.pick(POST, '3.1.0', '1.21.9', ['java'])
        _, files = mchub.pick(POST, '3.1.0', '1.21.9', ['datapack'], label='old')
        self.assertEqual(labels(files), ['Old'])

    def test_external_links_are_refused(self):
        with self.assertRaises(mchub.NoMatch) as caught:
            mchub.pick(POST, '3.1.0', targets=['dp'], label='modrinth')
        self.assertIn('https://modrinth.com/x', str(caught.exception))

    def test_post_level_beta_marks_every_release(self):
        self.assertTrue(all(r['beta'] for r in mchub.rows({**POST, 'beta': True})))
        self.assertFalse(any(r['beta'] for r in mchub.rows(POST) if r['version'] == '3.1.0'))

    def test_unknown_target_words_are_refused(self):
        with self.assertRaises(ValueError):
            mchub.wanted('skin')
        self.assertEqual(mchub.wanted('Java-Pack'), mchub.wanted('java'))


if __name__ == '__main__':
    unittest.main()
