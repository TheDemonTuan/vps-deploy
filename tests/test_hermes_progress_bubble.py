"""patches/gateway/run_turn_runner.py: Telegram tool progress never edits a bubble something sits below.

Needs Hermes itself (HERMES_SRC, default /opt/hermes, and its interpreter); skipped elsewhere:
  HERMES_HOME=$(mktemp -d) /opt/hermes/.venv/bin/python -B -m unittest tests.test_hermes_progress_bubble -v
"""
import importlib.util
import os
import queue
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'platform/hermes/patches/gateway/run_turn_runner.py'

try:
    sys.path.append(os.environ.get('HERMES_SRC', '/opt/hermes'))
    import gateway  # noqa: F401  (the package the patch belongs to)
    from gateway.config import Platform
    from gateway.platforms.base import SendResult
    spec = importlib.util.spec_from_file_location('gateway.run_turn_runner', PATCH)
    runner_module = importlib.util.module_from_spec(spec)
    sys.modules['gateway.run_turn_runner'] = runner_module  # this checkout's patch, not the image's file
    spec.loader.exec_module(runner_module)
    SKIP = None
except ImportError as err:
    SKIP = f'Hermes not importable: {err}'


class Adapter:
    """Telegram stand-in: ids grow per chat like Telegram's; every send and edit is logged."""
    name = 'fake'
    _effective_update_message = staticmethod(lambda update: update)

    def __init__(self):
        self.calls, self.last_id = [], 100

    @staticmethod
    def _effective_message_thread_id(msg):
        return msg.thread

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.last_id += 1
        self.calls.append(('send', self.last_id, content))
        return SendResult(success=True, message_id=str(self.last_id))

    async def edit_message(self, chat_id, message_id, content, *, finalize=False, metadata=None):
        self.calls.append(('edit', int(message_id), content))
        return SendResult(success=True, message_id=message_id)

    def receive(self, thread):
        """A user's message arriving in the chat (what each Telegram handler reads first)."""
        self.last_id += 1
        self._effective_update_message(SimpleNamespace(chat=SimpleNamespace(id=-1001), message_id=self.last_id, thread=thread))


@unittest.skipIf(SKIP, SKIP)
class ProgressBubble(unittest.IsolatedAsyncioTestCase):
    def setUp(self, platform=None):
        self.ctx = SimpleNamespace(
            source=SimpleNamespace(chat_id='-1001', platform=platform or Platform.TELEGRAM),
            progress_grouping='accumulate', _progress_metadata={'thread_id': '7'}, _progress_reply_to=None,
            _cleanup_progress=True, _cleanup_msg_ids=[], last_progress_msg=[None], repeat_count=[0],
            progress_queue=queue.Queue())
        self.runner = runner_module.TurnRunner.__new__(runner_module.TurnRunner)
        self.runner._ctx = self.ctx
        self.adapter = Adapter()
        self.st = self.runner._progress_edit_state(self.adapter)

    async def line(self, text):
        msg = self.runner._progress_absorb(self.st, text)
        await self.runner._progress_send_or_edit(self.st, msg)

    def notice(self, text, thread='7'):
        return self.adapter.send('-1001', text, metadata={'thread_id': thread})

    def edits_of(self, message_id):
        return [c for c in self.adapter.calls if c[:2] == ('edit', message_id)]

    async def test_heartbeat_below_bubble_opens_a_new_one(self):
        await self.line('L1')
        await self.line('L2')
        await self.notice('⏳ heartbeat')
        self.runner._progress_absorb(self.st, 'P')  # held by the edit throttle, never shown
        await self.line('L3')
        await self.line('L4')
        self.assertEqual(self.adapter.calls, [
            ('send', 101, 'L1'), ('edit', 101, 'L1\nL2'), ('send', 102, '⏳ heartbeat'),
            ('send', 103, 'P\nL3'), ('edit', 103, 'P\nL3\nL4')])
        self.assertEqual(self.ctx._cleanup_msg_ids, ['101', '103'])  # cleanup_progress deletes both

    async def test_user_message_below_bubble_opens_a_new_one(self):
        await self.line('L1')
        self.adapter.receive('7')
        await self.line('L2')
        self.assertEqual(self.adapter.calls, [('send', 101, 'L1'), ('send', 103, 'L2')])

    async def test_message_in_another_topic_keeps_editing(self):
        await self.line('L1')
        await self.notice('other topic', thread='9')
        self.adapter.receive('9')
        await self.line('L2')
        self.assertEqual(self.adapter.calls[-1], ('edit', 101, 'L1\nL2'))

    async def test_repeat_of_buried_line_restarts_below(self):
        await self.line('X')
        await self.notice('✅ background task done')
        self.runner._progress_absorb(self.st, ('__dedup__', 'X', 1))
        await self.runner._progress_send_or_edit(self.st, 'X')
        self.assertEqual(self.adapter.calls[-1], ('send', 103, 'X (×2)'))
        self.assertEqual(self.edits_of(101), [])

    async def test_reset_keeps_lines_the_bubble_never_showed(self):
        await self.line('L1')
        self.runner._progress_absorb(self.st, 'L2')  # throttled when the approval/clarify/reply reset lands
        self.runner._reset_progress_bubble(self.st)
        await self.line('L3')
        self.assertEqual(self.adapter.calls, [('send', 101, 'L1'), ('send', 102, 'L2\nL3')])

    async def test_overflow_of_buried_bubble_never_edits_it(self):
        self.adapter.MAX_MESSAGE_LENGTH = 200
        self.st = self.runner._progress_edit_state(self.adapter)
        await self.line('A' * 60)
        await self.notice('⏳ heartbeat')
        for c in 'BCD':
            self.runner._progress_absorb(self.st, c * 60)
        self.assertTrue(await self.runner._roll_progress_overflow_if_needed(self.st))
        self.assertEqual(self.edits_of(101), [])
        self.assertEqual([c[0] for c in self.adapter.calls], ['send'] * 4)

    async def test_cancel_drain_never_edits_buried_bubble(self):
        await self.line('L1')
        await self.notice('final answer')
        self.ctx.progress_queue.put('L2')
        await self.runner._drain_progress_on_cancel(self.st)
        self.assertEqual(self.edits_of(101), [])

    async def test_other_platforms_untouched(self):
        self.setUp(platform=Platform.DISCORD)
        await self.line('L1')
        await self.notice('x')
        await self.line('L2')
        self.assertNotIn('send', self.adapter.__dict__)
        self.assertEqual(self.adapter.calls[-1], ('edit', 101, 'L1\nL2'))


if __name__ == '__main__':
    unittest.main()
