"""The orchestrator's order, stop and fleet rollback, with a fake host transport."""
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from rollout import decide, proved_after_disconnect, rollout  # noqa: E402

HOSTS = ["n1", "n2", "n3"]


def fleet(fails=(), rollback_fails=()):
    calls = []

    def run(host, operation):
        calls.append((operation, host))
        return (host, operation) not in fails and (operation != "rollback" or host not in rollback_fails)
    return calls, run


def gate(calls, outcome=True):
    def check(host):
        calls.append(("gate", host))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    return check


def observed(requests=1000, errors=0, code=200, ms=100, paths=("/", "/api/posts")):
    """One verify answer: 3 samples per path (6 in all) and the node's counters, or None."""
    return {"samples": {path: [[code, ms]] * 3 for path in paths},
            "counters": None if requests is None else {"requests": requests, "errors": errors}}


class PromotionGate(unittest.TestCase):
    def test_gate_runs_once_after_first_host_before_promotion(self):
        calls, run = fleet()
        self.assertEqual(rollout(HOSTS, "deploy", run, gate(calls)), (None, {}))
        self.assertEqual(calls, [("deploy", "n1"), ("gate", "n1"), ("deploy", "n2"), ("deploy", "n3")])

    def test_failed_gate_rolls_back_first_host_and_promotes_nothing(self):
        calls, run = fleet()
        self.assertEqual(rollout(HOSTS, "deploy", run, gate(calls, False)), ("n1", {"n1": True}))
        self.assertEqual(calls, [("deploy", "n1"), ("gate", "n1"), ("rollback", "n1")])

    def test_gate_rollback_failure_is_reported(self):
        calls, run = fleet(rollback_fails={"n1"})
        self.assertEqual(rollout(HOSTS, "deploy", run, gate(calls, False)), ("n1", {"n1": False}))

    def test_gate_error_rolls_back_first_host(self):
        calls, run = fleet()
        self.assertEqual(rollout(HOSTS, "deploy", run, gate(calls, RuntimeError("ssh dropped"))), ("n1", {"n1": True}))
        self.assertEqual(calls, [("deploy", "n1"), ("gate", "n1"), ("rollback", "n1")])

    def test_gate_not_used_for_single_host_or_other_operations(self):
        calls, run = fleet()
        self.assertEqual(rollout(["n1"], "deploy", run, gate(calls, False)), (None, {}))
        self.assertEqual(rollout(HOSTS, "reconcile", run, gate(calls, False)), (None, {}))
        self.assertNotIn("gate", [operation for operation, _ in calls])

    def test_decide_clean_organic_traffic_passes(self):
        passed, reason = decide(observed(), observed(1000), observed(1000 + 6 + 500, 2))
        self.assertTrue(passed, reason)
        self.assertIn("organic", reason)

    def test_decide_error_status_fails(self):
        after = observed(1500)
        after["samples"]["/api/posts"][1] = [503, 40]
        passed, reason = decide(observed(), observed(1000), after)
        self.assertFalse(passed)
        self.assertIn("/api/posts", reason)
        self.assertIn("503", reason)
        proved = observed(1000)
        proved["samples"]["/"][0] = [502, 40]
        self.assertFalse(decide(observed(), proved, observed(1500))[0])

    def test_decide_timeout_fails(self):
        self.assertFalse(decide(observed(), observed(1000), observed(1500, code=0, ms=5000))[0])

    def test_decide_latency_regression_fails(self):
        passed, reason = decide(observed(ms=300), observed(1000), observed(1500, ms=900))
        self.assertFalse(passed)
        self.assertIn("900", reason)
        # The limit is max(2 * before, before + 250): 600 ms here.
        self.assertTrue(decide(observed(ms=300), observed(1000), observed(1500, ms=600))[0])

    def test_decide_paths_changed_fails(self):
        self.assertFalse(decide(observed(), observed(1000), observed(1500, paths=("/",)))[0])

    def test_decide_missing_samples_fail(self):
        empty = observed(1500, paths=())
        self.assertFalse(decide(observed(paths=()), observed(1000, paths=()), empty)[0])
        for which in range(3):
            answers = [observed(), observed(1000), observed(1500)]
            answers[which]["samples"]["/api/posts"] = []
            with self.subTest(which=which):
                passed, reason = decide(*answers)
                self.assertFalse(passed)
                self.assertIn("missing samples", reason)

    def test_decide_low_traffic_is_synthetic_only(self):
        passed, reason = decide(observed(), observed(1000), observed(1000 + 6 + 12))
        self.assertTrue(passed, reason)
        self.assertIn("synthetic only", reason)

    def test_decide_counter_reset_is_synthetic_only(self):
        for proved, after in ((observed(1000), observed(5)), (observed(None), observed(1500)), (observed(1000), observed(None))):
            with self.subTest(proved=proved["counters"], after=after["counters"]):
                passed, reason = decide(observed(), proved, after)
                self.assertTrue(passed, reason)
                self.assertIn("synthetic only", reason)

    def test_decide_organic_errors_fail(self):
        passed, reason = decide(observed(), observed(1000, 10), observed(1000 + 6 + 200, 15))
        self.assertFalse(passed)
        self.assertIn("5/200", reason)

    def test_decide_subtracts_own_probe_samples(self):
        # 55 new requests, 6 of them the proved call's own samples: 49 organic, below MIN_REQUESTS.
        passed, reason = decide(observed(), observed(1000), observed(1000 + 6 + 49, 5))
        self.assertTrue(passed, reason)
        self.assertIn("synthetic only", reason)


    def test_redirect_instead_of_canonical_read_fails(self):
        self.assertFalse(decide(observed(), observed(code=302), observed(code=302))[0])


class Rollout(unittest.TestCase):
    def test_lost_receipt_requires_the_exact_healthy_deployment(self):
        active = dict(request_id='run', image='image', platform_ref='ref')
        status = dict(active=active, request_id='run', phase='complete', status='complete',
                      healthy=True, image='image', platform_ref='ref', configured_generation='g', observed_generation='g')
        with mock.patch('rollout.subprocess.run') as run:
            for changes in ({}, {'phase': 'status'}, {'active': dict(active, request_id='other')},
                            {'image': 'old'}, {'healthy': False}, {'observed_generation': 'stale'}, {'active': None}):
                run.return_value.stdout = json.dumps(dict(status, **changes))
                self.assertEqual(proved_after_disconnect(['status'], 'run', 'image', 'ref'), not changes)
            run.return_value.stdout = ''
            self.assertFalse(proved_after_disconnect(['status'], 'run', 'image', 'ref'))

    def test_every_host_in_registry_order(self):
        calls, run = fleet()
        self.assertEqual(rollout(HOSTS, "deploy", run), (None, {}))
        self.assertEqual(calls, [("deploy", "n1"), ("deploy", "n2"), ("deploy", "n3")])

    def test_a_failed_host_stops_it_and_moved_hosts_roll_back_newest_first(self):
        calls, run = fleet(fails={("n3", "deploy")}, rollback_fails={"n1"})
        self.assertEqual(rollout(HOSTS, "deploy", run), ("n3", {"n2": True, "n1": False}))
        self.assertEqual(calls, [("deploy", "n1"), ("deploy", "n2"), ("deploy", "n3"),
                                 ("rollback", "n2"), ("rollback", "n1")])

    def test_first_host_failing_moves_nothing(self):
        calls, run = fleet(fails={("n1", "deploy")})
        self.assertEqual(rollout(HOSTS, "deploy", run), ("n1", {}))
        self.assertEqual(calls, [("deploy", "n1")])

    def test_other_operations_stop_without_rolling_back(self):
        calls, run = fleet(fails={("n2", "reconcile")})
        self.assertEqual(rollout(HOSTS, "reconcile", run), ("n2", {}))
        self.assertEqual(calls, [("reconcile", "n1"), ("reconcile", "n2")])


if __name__ == "__main__":
    unittest.main()
