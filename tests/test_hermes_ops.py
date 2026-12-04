import base64
import importlib.machinery
import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('hermes_ops', str(ROOT / 'platform/hermes/hermes-ops.py'))
ops = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(ops)

# RFC 6238 appendix B, SHA-1 (the last 6 of its 8 digits).
RFC_SECRET = base64.b32encode(b'12345678901234567890').decode()


class HermesOpsUnlock(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        ops.STATE = f'{self.dir.name}/state'
        ops.SECRET = f'{self.dir.name}/secret'
        Path(ops.SECRET).write_text(RFC_SECRET + '\n')

    def tearDown(self):
        self.dir.cleanup()

    def test_codes_match_rfc_6238(self):
        for t, code in ((59, '287082'), (1111111109, '081804'), (1234567890, '005924'), (2000000000, '279037')):
            self.assertEqual(ops.totp(RFC_SECRET, t // 30), code)

    def test_a_code_unlocks_once_for_its_session(self):
        now = 1234567890
        code = ops.totp(RFC_SECRET, now // 30)
        self.assertEqual(ops.unlock(code, now, 'chat-a'), now + ops.UNLOCK_SECONDS)
        self.assertEqual(ops.state('session'), 'chat-a')
        self.assertEqual(ops.unlocked_until(now + 60), now + ops.UNLOCK_SECONDS)
        self.assertEqual(ops.unlocked_until(now + ops.UNLOCK_SECONDS), 0)
        # The same code again, or the code just before it, is a replay.
        self.assertEqual(ops.unlock(code, now + 5, 'chat-a'), 0)
        self.assertEqual(ops.unlock(ops.totp(RFC_SECRET, now // 30 - 1), now + 5, 'chat-a'), 0)

    def test_a_code_stays_good_for_ten_minutes(self):
        now = 1234567890
        self.assertEqual(ops.unlock(ops.totp(RFC_SECRET, now // 30 - 21), now, 'chat-a'), 0)
        self.assertEqual(ops.unlock(ops.totp(RFC_SECRET, now // 30 - 20), now, 'chat-a'), now + ops.UNLOCK_SECONDS)

    def test_wrong_codes_lock_the_checks_out(self):
        now = 1234567890
        for i in range(ops.FAILS_ALLOWED - 1):
            self.assertEqual(ops.unlock('000000', now + i, 'chat-a'), 0)
        self.assertEqual(ops.lockout(now + 10), 0)
        self.assertEqual(ops.unlock('000000', now + 10, 'chat-a'), 0)
        self.assertEqual(ops.lockout(now + 11), now + ops.FAILS_WINDOW)
        self.assertEqual(ops.lockout(now + ops.FAILS_WINDOW + 10), 0)


class HermesOpsGithub(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        ops.GITHUB = f'{self.dir.name}/github'
        Path(ops.GITHUB).write_text('owner-token\n')

    def tearDown(self):
        self.dir.cleanup()

    def test_the_owner_token_signs_the_request_and_the_body_keeps_its_spaces(self):
        sent = []

        def urlopen(req, timeout):
            sent.append(req)
            return mock.MagicMock(**{'__enter__.return_value': mock.Mock(status=200, read=lambda: b'{"id": 1}')})

        with mock.patch.object(ops.urllib.request, 'urlopen', urlopen), redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(SystemExit) as done:
            ops.api('github', 'POST /repos/o/r/pulls/7/reviews {"event": "APPROVE", "body": "plan checked"}')
        self.assertEqual(done.exception.code, 0)
        req = sent[0]
        self.assertEqual((req.get_method(), req.full_url), ('POST', 'https://api.github.com/repos/o/r/pulls/7/reviews'))
        self.assertEqual(req.data, b'{"event": "APPROVE", "body": "plan checked"}')
        self.assertEqual(req.get_header('Authorization'), 'Bearer owner-token')
        self.assertEqual(out.getvalue(), 'HTTP 200\n{"id": 1}\n')

    def test_a_bad_method_or_path_is_refused_before_any_call(self):
        for args in ('get /user', 'GET user', 'SUDO /user'):
            with mock.patch.object(ops.urllib.request, 'urlopen') as urlopen, mock.patch('sys.stderr', io.StringIO()), \
                    self.assertRaises(SystemExit) as done:
                ops.api('github', args)
            self.assertEqual(done.exception.code, 2)
            urlopen.assert_not_called()


class HermesOpsCloudflare(unittest.TestCase):
    ACCOUNT = 'a' * 32

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        ops.CLOUDFLARE = f'{self.dir.name}/cloudflare'
        ops.STATE = f'{self.dir.name}/state'
        Path(ops.CLOUDFLARE).write_text('cf-owner\n')

    def tearDown(self):
        self.dir.cleanup()

    def call(self, args, answer):
        sent = []

        def urlopen(req, timeout):
            sent.append(req)
            return mock.MagicMock(**{'__enter__.return_value': mock.Mock(status=200, read=lambda: answer)})

        with mock.patch.object(ops.urllib.request, 'urlopen', urlopen), redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(SystemExit) as done:
            ops.api('cloudflare', args)
        self.assertEqual(done.exception.code, 0)
        return sent[0], out.getvalue()

    def test_a_new_token_is_kept_on_the_node_and_only_its_placeholder_printed(self):
        req, out = self.call(f'POST /accounts/{self.ACCOUNT}/tokens {{"name": "live"}}',
                             b'{"success": true, "result": {"id": "t1", "value": "cfut_secret"}}')
        self.assertEqual(req.full_url, f'https://api.cloudflare.com/client/v4/accounts/{self.ACCOUNT}/tokens')
        self.assertEqual(req.get_header('Authorization'), 'Bearer cf-owner')
        self.assertNotIn('cfut_secret', out)
        self.assertIn('{{new_token}}', out)
        # The next request carries it, still unprinted.
        req, out = self.call(f'PUT /accounts/{self.ACCOUNT}/workers/scripts/w/secrets '
                             '{"name": "T", "text": "{{new_token}}", "type": "secret_text"}', b'{"success": true}')
        self.assertEqual(req.data, b'{"name": "T", "text": "cfut_secret", "type": "secret_text"}')
        self.assertNotIn('cfut_secret', out)

    def test_a_rolled_token_is_hidden_too(self):
        _, out = self.call(f'PUT /user/tokens/{"b" * 32}/value {{}}', b'{"success": true, "result": "cfut_rolled"}')
        self.assertNotIn('cfut_rolled', out)
        self.assertEqual(ops.state('new_token'), 'cfut_rolled')

    def test_the_placeholder_without_a_new_token_is_refused_before_any_call(self):
        with mock.patch.object(ops.urllib.request, 'urlopen') as urlopen, mock.patch('sys.stderr', io.StringIO()), \
                self.assertRaises(SystemExit) as done:
            ops.api('cloudflare', 'PUT /x {"text": "{{new_token}}"}')
        self.assertEqual(done.exception.code, 2)
        urlopen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
