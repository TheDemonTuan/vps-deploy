import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
spec = importlib.util.spec_from_file_location("ai_office", Path(__file__).parents[1] / "ai_office.py")
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)
SHA = "a" * 40
OLD = "b" * 40
OLD_VERSION = "00000000-0000-0000-0000-000000000001"
NEW_VERSION = "00000000-0000-0000-0000-000000000002"


def artifact(root, extra=None):
    files = {"manifest.json": json.dumps({**adapter.MANIFEST, "source_sha": SHA}), "SHA256SUMS": "x",
             "worker/index.js": "export default {}", "public/index.html": "<title>AI Office</title>",
             "public/assets/index-1.js": "x", "public/_headers": "/*"}
    files.update(extra or {})
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


class FakeApi:
    def __init__(self):
        self.restores = []

    def deploy(self, worker, version_id, message):
        self.restores.append(version_id)


class ArtifactTests(unittest.TestCase):
    def test_accepts_only_the_worker_and_its_assets(self):
        for extra in ({"wrangler.jsonc": "{}"}, {"public/wrangler.json": "{}"}, {"public/assets/index.js.map": "x"},
                      {"public/.env": "x"}, {"worker/other.js": "x"}, {"manifest.json": json.dumps({**adapter.MANIFEST, "source_sha": OLD})}):
            with self.subTest(extra=list(extra)), tempfile.TemporaryDirectory() as temp:
                with self.assertRaises(adapter.DeployError):
                    adapter.validate_artifact(artifact(Path(temp), extra), SHA)
        with tempfile.TemporaryDirectory() as temp:
            adapter.validate_artifact(artifact(Path(temp)), SHA)


class PublishTests(unittest.TestCase):
    def run_publish(self, before, after, smoke_ok=True):
        api, summary = FakeApi(), {}
        lives = iter([before, after])
        smoke = (lambda sha, timeout=90: {"sha": sha}) if smoke_ok else unittest.mock.Mock(side_effect=adapter.DeployError("down"))
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(adapter, "live", lambda _api: next(lives)), \
                patch.object(adapter, "smoke", smoke), \
                patch.object(adapter, "deploy") as deploy:
            try:
                adapter.execute(api, artifact(Path(temp)), SHA, "publish", summary)
            except adapter.DeployError:
                summary["raised"] = True
        return api, summary, deploy

    def test_current_release_is_only_checked(self):
        _, summary, deploy = self.run_publish((OLD_VERSION, SHA), None)
        self.assertEqual(summary["status"], "already_current")
        deploy.assert_not_called()

    def test_first_and_later_publish(self):
        for before in (None, (OLD_VERSION, OLD)):
            with self.subTest(before=before):
                api, summary, deploy = self.run_publish(before, (NEW_VERSION, SHA))
                self.assertEqual(summary["status"], "success")
                deploy.assert_called_once()
                self.assertEqual(api.restores, [])

    def test_failed_check_restores_the_previous_version(self):
        api, summary, _ = self.run_publish((OLD_VERSION, OLD), (NEW_VERSION, SHA), smoke_ok=False)
        self.assertTrue(summary["raised"])
        self.assertEqual(api.restores, [OLD_VERSION])

    def test_untagged_result_is_refused_before_traffic_checks(self):
        api, summary, _ = self.run_publish((OLD_VERSION, OLD), (NEW_VERSION, None))
        self.assertTrue(summary["raised"])
        self.assertNotEqual(summary["status"], "success")


if __name__ == "__main__":
    unittest.main()
