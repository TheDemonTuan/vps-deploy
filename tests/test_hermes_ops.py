import base64
import importlib.machinery
import importlib.util
import tempfile
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()
