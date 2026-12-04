import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('mchub', str(ROOT / 'platform/hermes/mchub.py'))
mchub = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(mchub)

A, B, C, D, E = ('/media/' + c * 32 for c in 'abcde')
POST = {'slug': 'saitama', 'title': 'Saitama', 'category': 'datapack', 'locale': 'en', 'beta': False, 'releases': [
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

    def test_newest_is_by_date_not_list_order(self):
        # Admins order releases by hand; the site picks the newest by date (mc-hub-api handlers_retention.go).
        post = {**POST, 'releases': POST['releases'][::-1]}
        release, files = mchub.pick(post, mc='26.3', targets=['bedrock'])
        self.assertEqual((release['version'], labels(files)), ('3.2.0', ['Bedrock']))
        self.assertEqual(mchub.rows(post)[0]['version'], '3.2.0')

    def test_versions_equal_after_normalising_are_ambiguous_unless_exact(self):
        post = {**POST, 'releases': [{**POST['releases'][0], 'version': 'v3.2.0'}, {**POST['releases'][1], 'version': '3.2.0'}]}
        with self.assertRaises(mchub.NoMatch) as caught:
            mchub.pick(post, 'V3.2.0')
        self.assertIn('v3.2.0', str(caught.exception))
        self.assertEqual(mchub.pick(post, '3.2.0', targets=['datapack'], label='old')[0]['date'], '2026-11-01')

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


def zipped(entries, compression=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def media(body, name):
    return f'/media/{hashlib.sha256(body).hexdigest()[:32]}/{name}'


DATAPACK = zipped({'pack.mcmeta': json.dumps({'pack': {'pack_format': 88}}), 'data/s/function/a.mcfunction': 'say hi'})


class Response:
    """http.client.HTTPResponse as mchub reads it."""

    def __init__(self, body, status=200, length=-1):
        self.status, self.body = status, io.BytesIO(body)
        self.headers = {} if length is None else {'Content-Length': str(len(body) if length == -1 else length)}

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, n=-1):
        return self.body.read(n)


class Workspace(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(setattr, mchub, 'WORKSPACE', mchub.WORKSPACE)
        mchub.WORKSPACE = self.dir.name
        self.out = os.path.join(self.dir.name, 'out')

    def serve(self, response):
        return mock.patch.object(mchub, 'request', return_value=response)


class Download(Workspace):
    def test_a_verified_file_is_saved_once_and_never_overwritten(self):
        path = media(DATAPACK, 'pack.zip')
        with self.serve(Response(DATAPACK)):
            report = mchub.download(path, self.out)
        self.assertEqual((report['bytes'], report['sha256'], report['size_checked']),
                         (len(DATAPACK), hashlib.sha256(DATAPACK).hexdigest(), True))
        self.assertEqual((report['zip_ok'], report['kind'], report['pack']), (True, 'datapack', {'pack_format': 88}))
        self.assertEqual(Path(report['path']).read_bytes(), DATAPACK)
        with self.serve(Response(b'other')) as request, self.assertRaises(SystemExit):
            mchub.download(path, self.out)
        request.assert_not_called()
        self.assertEqual(Path(report['path']).read_bytes(), DATAPACK)

    def test_a_hash_or_size_mismatch_keeps_nothing(self):
        with self.serve(Response(DATAPACK)), self.assertRaises(SystemExit):
            mchub.download(media(b'other bytes', 'pack.zip'), self.out)
        self.assertEqual(os.listdir(self.out), [])
        with self.serve(Response(DATAPACK, length=len(DATAPACK) + 1)), self.assertRaises(SystemExit):
            mchub.download(media(DATAPACK, 'pack.zip'), self.out)
        self.assertEqual(os.listdir(self.out), [])

    def test_without_content_length_the_hash_alone_verifies(self):
        with self.serve(Response(DATAPACK, length=None)):
            report = mchub.download(media(DATAPACK, 'pack.zip'), self.out)
        self.assertEqual((report['bytes'], report['size_checked']), (len(DATAPACK), False))
        self.assertEqual(Path(report['path']).read_bytes(), DATAPACK)

    def test_a_zip_name_that_holds_no_zip_is_damaged(self):
        file = Path(self.dir.name, 'pack.zip')
        file.write_bytes(b'PK\x03\x04trunc')
        self.assertEqual(mchub.pack_info(str(file)), {'zip': True, 'zip_ok': False, 'kind': None, 'pack': {}})

    def test_paths_outside_the_media_pattern_are_refused_before_any_request(self):
        a = '/media/' + 'a' * 32
        for path in (a + '/../x.zip', a + '/a/b.zip', '/media/x/y.zip', a + '/.hidden', 'https://modrinth.com/x'):
            with self.subTest(path=path), self.serve(Response(DATAPACK)) as request, self.assertRaises(SystemExit):
                mchub.download(path, self.out)
            request.assert_not_called()

    def test_the_output_stays_in_the_workspace(self):
        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        link = os.path.join(self.dir.name, 'link')
        os.symlink(elsewhere.name, link)
        for out in (elsewhere.name, link):
            with self.subTest(out=out), self.serve(Response(DATAPACK)) as request, self.assertRaises(SystemExit):
                mchub.download(media(DATAPACK, 'pack.zip'), out)
            request.assert_not_called()
        self.assertEqual(os.listdir(elsewhere.name), [])

    def test_pack_kind_from_contents(self):
        cases = {
            DATAPACK: ('datapack', {'pack_format': 88}),
            zipped({'pack.mcmeta': '{"pack": {"min_format": 88, "max_format": 94}}', 'data/a': '', 'assets/b': ''}):
                ('datapack+resourcepack', {'min_format': 88, 'max_format': 94}),
            zipped({'BP/manifest.json': '{}', 'RP/manifest.json': '{}'}): ('bedrock', {}),
            zipped({'fabric.mod.json': '{}'}): ('fabric', {}),
            zipped({'Saitama/pack.mcmeta': '{}', 'Saitama/data/a': ''}): ('unknown', {}),
        }
        for i, (body, (kind, pack)) in enumerate(cases.items()):
            file = Path(self.dir.name, f'{i}.zip')
            file.write_bytes(body)
            with self.subTest(kind=kind):
                self.assertEqual(mchub.pack_info(str(file)), {'zip': True, 'zip_ok': True, 'kind': kind, 'pack': pack})
        file = Path(self.dir.name, 'pack.rar')
        file.write_bytes(b'not a zip')
        self.assertEqual(mchub.pack_info(str(file))['zip'], False)

    def test_kind_matches_target(self):
        for target, kind in (('datapack', 'datapack+resourcepack'), ('addon', 'bedrock'), ('mod', 'fabric'), ('map', 'unknown')):
            self.assertTrue(mchub.kind_matches(target, kind), (target, kind))
        for target, kind in (('resourcepack', 'datapack'), ('datapack', 'unknown'), ('forge', 'fabric')):
            self.assertFalse(mchub.kind_matches(target, kind), (target, kind))


class Cli(Workspace):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mchub.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_the_key_goes_only_into_the_authorization_header(self):
        sent = []

        class Connection:
            def __init__(self, host, timeout=None):
                self.host = host

            def request(self, method, path, headers=None):
                sent.append((self.host, method, path, headers))

            def getresponse(self):
                return Response(b'{"error": {"code": "UNAUTHENTICATED"}}', status=401)

        with mock.patch.dict(os.environ, {'MCHUB_KEY': 's3cr3t'}), \
                mock.patch.object(mchub.http.client, 'HTTPSConnection', Connection), \
                self.assertRaises(SystemExit) as done:
            self.run_main('show', 'saitama')
        host, method, path, headers = sent[0]
        self.assertEqual((host, method, path), ('thedemontuan.dev', 'GET', '/api/bot/posts/saitama'))
        self.assertEqual(headers['Authorization'], 'Bearer s3cr3t')
        self.assertTrue(headers['User-Agent'].startswith('mchub/'))
        self.assertIn('401', str(done.exception.code))
        self.assertNotIn('s3cr3t', str(done.exception.code))

    def test_a_missing_key_stops_before_any_request(self):
        with mock.patch.dict(os.environ), mock.patch.object(mchub.http.client, 'HTTPSConnection') as connection, \
                self.assertRaises(SystemExit) as done:
            os.environ.pop('MCHUB_KEY', None)
            self.run_main('show', 'saitama')
        self.assertIn('MCHUB_KEY is not set', str(done.exception.code))
        connection.assert_not_called()

    def get_one(self, body, name='saitama-dp.zip'):
        post = {**POST, 'releases': [{'version': '3.2.0', 'date': '2026-12-04', 'downloads': [
            {'label': 'Datapack', 'target': 'datapack', 'mcVersion': '26.3', 'url': media(body, name)}]}]}
        with mock.patch.object(mchub, 'api', return_value=post), \
                mock.patch.object(mchub, 'request', side_effect=lambda path: Response(body)):
            return self.run_main('get', 'saitama', '--target', 'datapack')

    def test_a_zip_that_holds_no_zip_exits_1(self):
        code, out, err = self.get_one(b'PK\x03\x04trunc')
        self.assertEqual(code, 1)
        self.assertIn('DAMAGED', out)

    def test_a_bad_crc_is_damaged_and_exits_1(self):
        body = zipped({'pack.mcmeta': '{"pack": {"pack_format": 88}}', 'data/s/function/a.mcfunction': 'say hi'}, zipfile.ZIP_STORED)
        code, out, err = self.get_one(body.replace(b'say hi', b'say ho', 1))
        self.assertEqual(code, 1)
        self.assertIn('damaged', err)

    def test_show_names_the_posts_locale(self):
        with mock.patch.object(mchub, 'api', return_value={**POST, 'slug': 'saitama-vi', 'locale': 'vi'}):
            code, out, _ = self.run_main('show', 'saitama-vi')
        self.assertEqual(code, 0)
        self.assertIn('saitama-vi: Saitama (datapack, vi)', out)

    def test_an_ambiguous_get_exits_3_with_candidates(self):
        with mock.patch.object(mchub, 'api', return_value=POST):
            code, out, err = self.run_main('get', 'saitama', '--target', 'datapack')
        self.assertEqual(code, 3)
        self.assertIn('Datapack 1.21', out)
        self.assertIn('--all', err)

    def test_two_search_hits_are_listed_not_guessed(self):
        hits = {'items': [{'slug': 'saitama', 'title': 'Saitama', 'locale': 'en'}, {'slug': 'saitama-vi', 'title': 'Saitama', 'locale': 'vi'}]}
        with mock.patch.object(mchub, 'api', side_effect=lambda path: hits if '?' in path else None):
            code, out, _ = self.run_main('show', 'saitam')
        self.assertEqual(code, 3)
        self.assertIn('saitama-vi', out)

    def test_one_search_hit_is_used_and_named(self):
        hits = {'items': [{'slug': 'saitama', 'title': 'Saitama'}]}
        answers = {'/api/bot/posts/saitama': POST}
        with mock.patch.object(mchub, 'api', side_effect=lambda path: hits if '?' in path else answers.get(path)):
            code, out, err = self.run_main('show', 'saitam')
        self.assertEqual(code, 0)
        self.assertIn('saitama', err)
        self.assertIn('Datapack 1.21', out)

    def test_get_saves_into_the_default_dir_and_flags_a_kind_mismatch(self):
        release = {'version': '3.2.0', 'beta': True, 'downloads': [
            {'label': 'Datapack', 'target': 'datapack', 'mcVersion': '26.3', 'url': media(DATAPACK, 'saitama-dp.zip')},
            {'label': 'Resource pack', 'target': 'resourcepack', 'mcVersion': '26.3', 'url': media(DATAPACK, 'saitama-rp.zip')}]}
        post = {**POST, 'releases': [release]}
        with mock.patch.object(mchub, 'api', return_value=post), \
                mock.patch.object(mchub, 'request', side_effect=lambda path: Response(DATAPACK)):
            code, out, err = self.run_main('get', 'saitama', '--mc', '26.3', '--target', 'datapack')
            self.assertEqual(code, 0, err)
            self.assertTrue(Path(self.dir.name, 'mchub/saitama-3.2.0/saitama-dp.zip').is_file())
            code, out, err = self.run_main('get', 'saitama', '--target', 'resourcepack', '--json')
        self.assertEqual(code, 5)
        self.assertIn('WARNING', err)
        self.assertEqual((json.loads(out)[0]['kind'], json.loads(out)[0]['locale']), ('datapack', 'en'))


if __name__ == '__main__':
    unittest.main()
