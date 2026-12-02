"""cloudflare-infra.yml's secret gate and main apply, run the way a GitHub-hosted runner runs them."""
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/cloudflare-infra.yml"
GATED = "steps.check_secrets.outputs.has_secrets == 'true'"
# Who gets the secrets on a pull request: only runs the owner or Renovate started.
TRUSTED = ("${{ github.event_name != 'pull_request' || contains(fromJSON('[\"TheDemonTuan\", "
           "\"thedemontuan-renovate-oss[bot]\"]'), github.triggering_actor) }}")
SECRETS = {"HAS_TOKEN": "CLOUDFLARE_TOFU_TOKEN", "HAS_S3_KEY": "TOFU_STATE_ACCESS_KEY_ID",
           "HAS_S3_SECRET": "TOFU_STATE_SECRET_ACCESS_KEY", "HAS_PASSPHRASE": "TOFU_ENCRYPTION_PASSPHRASE"}
MAIN_PUSH = {"TRUSTED": "true", "ACTOR": "TheDemonTuan", "REQUIRE_APPLY": "true", **{flag: "true" for flag in SECRETS}}
FAKE_TOFU = '#!/usr/bin/env bash\necho "$*" >> "$TOFU_LOG"\n[[ $1 == plan ]] && exit "$PLAN_RC"\nexit "$APPLY_RC"\n'


def infra_steps():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["infra"]["steps"]


def step(key, value):
    return next(found for found in infra_steps() if found.get(key) == value)


def secret_expressions(found):
    """The ${{ }} expressions that read secrets wherever a step expands them: env, with and its run script.
    `secrets` as a word also catches secrets['NAME'] and toJSON(secrets)."""
    texts = [*(found.get("env") or {}).values(), *(found.get("with") or {}).values(), found.get("run", "")]
    return [expression for text in texts for expression in re.findall(r"\$\{\{.*?\}\}", str(text), re.S)
            if re.search(r"\bsecrets\b", expression)]


def ungated_secret_steps(steps):
    """Steps, other than the check itself, that read secrets without waiting for the check."""
    return [found.get("name") for found in steps
            if found.get("id") != "check_secrets" and secret_expressions(found) and GATED not in found.get("if", "")]


def value_reads(found):
    """Secret reads in a step that see more than whether the secret is set."""
    return [expression for expression in secret_expressions(found)
            if not re.fullmatch(r"\$\{\{ secrets\.[A-Z0-9_]+ != '' \}\}", expression)]


class CloudflareInfraWorkflow(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.output = self.root / "output"
        self.summary = self.root / "summary"
        self.output.touch()
        self.summary.touch()

    def run_step(self, found, env):
        # A run step without `shell:` runs as `bash -e {0}` with the step's env and the runner's files.
        script = self.root / "step.sh"
        script.write_text(found["run"], encoding="utf-8")
        environment = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(self.output),
                       "GITHUB_STEP_SUMMARY": str(self.summary), **env}
        return subprocess.run(["bash", "--noprofile", "--norc", "-e", str(script)], env=environment,
                              capture_output=True, text=True, timeout=30)

    def check(self, **changes):
        return self.run_step(step("id", "check_secrets"), {**MAIN_PUSH, **changes})

    def apply(self, plan_rc, apply_rc=0):
        """Run the main plan/apply step against a fake tofu; returns the result and tofu's argv lines."""
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "tofu").write_text(FAKE_TOFU, encoding="utf-8")
        (bin_dir / "tofu").chmod(0o755)
        log = self.root / "tofu.log"
        result = self.run_step(step("name", "Plan and Apply OpenTofu changes (main)"),
                               {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "TOFU_LOG": str(log),
                                "PLAN_RC": str(plan_rc), "APPLY_RC": str(apply_rc)})
        return result, log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def assertDetailedPlan(self, call):
        words = call.split()
        self.assertEqual(words[0], "plan")
        self.assertIn("-detailed-exitcode", words)
        self.assertIn("-out=tfplan", words)

    # The secret gate.

    def test_main_push_missing_any_secret_fails(self):
        for flag, name in SECRETS.items():
            with self.subTest(missing=name):
                self.output.write_text("")
                result = self.check(**{flag: "false"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error title=Cloudflare Infra::", result.stdout)
                self.assertIn(name, result.stdout)
                self.assertNotIn("has_secrets=true", self.output.read_text())

    def test_main_push_with_all_secrets_plans(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "has_secrets=true\n")

    def test_untrusted_pull_request_gets_no_secrets(self):
        result = self.check(TRUSTED="false", REQUIRE_APPLY="false", ACTOR="tdt-hermes[bot]")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "has_secrets=false\n")
        summary = self.summary.read_text()
        self.assertIn("Cloudflare infra: skipped", summary)
        self.assertIn("tdt-hermes[bot]", summary)

    def test_trusted_pull_request_missing_secret_still_skips(self):
        result = self.check(REQUIRE_APPLY="false", HAS_TOKEN="false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "has_secrets=false\n")
        summary = self.summary.read_text()
        self.assertIn("Cloudflare infra: skipped", summary)
        self.assertIn("CLOUDFLARE_TOFU_TOKEN", summary)

    # GitHub evaluates these expressions, not this test: pinned so neither the pull-request isolation
    # nor the fail-closed main apply can be switched off unseen.
    def test_isolation_expression_unchanged(self):
        self.assertEqual(step("id", "check_secrets")["env"]["TRUSTED"], TRUSTED)

    def test_apply_required_exactly_on_main_push(self):
        self.assertEqual(step("id", "check_secrets")["env"]["REQUIRE_APPLY"],
                         "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' }}")

    def test_ungated_check_reads_only_secret_presence(self):
        # The check step runs on every pull request, untrusted ones too: it may see whether a secret
        # is set, never its value.
        check = step("id", "check_secrets")
        self.assertTrue(secret_expressions(check))
        self.assertEqual(value_reads(check), [])

    def test_secret_bearing_steps_are_gated(self):
        self.assertTrue(any(secret_expressions(found) for found in infra_steps() if found.get("id") != "check_secrets"))
        self.assertEqual(ungated_secret_steps(infra_steps()), [])

    # The two guards above, against synthetic workflow fragments: dummy expressions, never executed.

    def test_guard_finds_ungated_secret_reads_anywhere_a_step_expands_them(self):
        leaks = [{"name": "env", "env": {"TOKEN": "${{ secrets.DUMMY_TOKEN }}"}},
                 {"name": "with", "uses": "dummy/action@v0", "with": {"token": "${{ secrets.DUMMY_TOKEN }}"}},
                 {"name": "run", "run": 'curl -H "Authorization: ${{ secrets.DUMMY_TOKEN }}" https://example.invalid'},
                 {"name": "index", "run": "echo \"${{ secrets['DUMMY_TOKEN'] }}\""},
                 {"name": "whole context", "run": 'echo "${{ toJSON(secrets) }}"'}]
        for leak in leaks:
            with self.subTest(fragment=leak["name"]):
                self.assertEqual(ungated_secret_steps([{"id": "check_secrets", "run": "true"}, leak]), [leak["name"]])

    def test_guard_accepts_gated_secret_reads_and_plain_text(self):
        steps = [{"name": "gated", "if": GATED + " && github.ref == 'refs/heads/main'",
                  "run": 'tofu plan -var "token=${{ secrets.DUMMY_TOKEN }}"'},
                 {"name": "prose", "run": "echo 'the plan reads secrets only after the check'"}]
        self.assertEqual(ungated_secret_steps(steps), [])

    def test_presence_check_rejects_value_reads(self):
        fragments = {"env": {"id": "check_secrets", "env": {"TOKEN": "${{ secrets.DUMMY_TOKEN }}"}},
                     "run": {"id": "check_secrets", "env": {"HAS_TOKEN": "${{ secrets.DUMMY_TOKEN != '' }}"},
                             "run": 'echo "${{ secrets.DUMMY_TOKEN }}"'},
                     "mixed": {"id": "check_secrets", "run": "echo \"${{ secrets.DUMMY_A != '' && secrets.DUMMY_B }}\""}}
        for where, fragment in fragments.items():
            with self.subTest(fragment=where):
                self.assertEqual(len(value_reads(fragment)), 1, value_reads(fragment))

    def test_presence_check_accepts_presence_only(self):
        fragment = {"id": "check_secrets", "env": {"HAS_TOKEN": "${{ secrets.DUMMY_TOKEN != '' }}"},
                    "run": "[ \"${{ secrets.DUMMY_TOKEN != '' }}\" = true ]"}
        self.assertEqual(value_reads(fragment), [])

    # The main apply and its reported outcome.

    def test_main_no_changes_skips_apply(self):
        result, calls = self.apply(plan_rc=0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertDetailedPlan(calls[0])
        self.assertIn("Cloudflare infra: no changes", self.summary.read_text())

    def test_main_changes_are_applied_from_the_saved_plan(self):
        result, calls = self.apply(plan_rc=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2, calls)
        self.assertDetailedPlan(calls[0])
        self.assertEqual(calls[1], "apply -auto-approve tfplan")
        self.assertIn("Cloudflare infra: applied", self.summary.read_text())

    def test_main_plan_error_fails_without_apply(self):
        result, calls = self.apply(plan_rc=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn("Cloudflare infra:", self.summary.read_text())

    def test_main_apply_error_is_not_reported_applied(self):
        result, calls = self.apply(plan_rc=2, apply_rc=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 2, calls)
        self.assertNotIn("applied", self.summary.read_text())


if __name__ == "__main__":
    unittest.main()
