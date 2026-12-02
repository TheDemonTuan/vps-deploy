"""Exercise registered caller validation without credentials or SSH."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts/check-caller.py"


class DeployActionBoundary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        platform = self.root / "platform"
        source = self.root / "source"
        for directory in (platform, source):
            directory.mkdir()
        # mc-hub-api names its replica hosts too: every host record.
        (platform / "registry").mkdir()
        shutil.copyfile(ROOT / "registry/mc-hub-api.yml", platform / "registry/mc-hub-api.yml")
        shutil.copytree(ROOT / "hosts", platform / "hosts")
        # The fixture caller also registers an ops and a security workflow (both checked below).
        fixture = platform / "registry/mc-hub-api.yml"
        raw = fixture.read_text()
        self.assertIn("  deploy_workflows: [deploy.yml]\n", raw)
        fixture.write_text(raw.replace("  deploy_workflows: [deploy.yml]\n",
                                       "  deploy_workflows: [deploy.yml, deploy-ops.yml]\n  security_workflows: [deploy.yml]\n"))
        sys.path.insert(0, str(ROOT / "lib"))
        self.addCleanup(sys.path.remove, str(ROOT / "lib"))
        from core import app_registration
        registration = app_registration(platform, "mc-hub-api")
        self.caller = registration["caller"]
        manifest = source / ".deploy/app.yml"
        manifest.parent.mkdir()
        manifest.write_text(yaml.safe_dump(registration["manifest"], sort_keys=False))
        workflows = source / ".github/workflows"
        workflows.mkdir(parents=True)
        self.workflow = workflows / "deploy.yml"
        self.workflow.write_text("jobs:\n  build:\n    uses: approved\n")
        (workflows / "deploy-ops.yml").write_text("jobs:\n  deploy:\n    steps:\n      - uses: approved\n")
        for directory in (platform, source):
            subprocess.run(["git", "init", "-q", str(directory)], check=True)
            subprocess.run(["git", "-C", str(directory), "add", "."], check=True)
            subprocess.run(["git", "-C", str(directory), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "fixture"], check=True)
        self.platform_sha = subprocess.check_output(["git", "-C", str(platform), "rev-parse", "HEAD"], text=True).strip()
        self.source_sha = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
        self.env = dict(APP="mc-hub-api", HOST="n1-oci-sin1-arm-4c24g", CALLER_REPO=self.caller["repository"],
                        CALLER_REF=self.caller["ref"], CALLER_SHA=self.source_sha, ACTION_REF=self.platform_sha,
                        SOURCE_SHA=self.source_sha, PLATFORM_REF=self.platform_sha, CONFIG=self.caller["config"],
                        OPERATION="deploy", COMPONENT="app", IMAGE_REF=registration["manifest"]["image"] + "@sha256:" + "b" * 64)
        self.pin = "TheDemonTuan/vps-deploy/.github/actions/deploy@" + self.platform_sha
        self.workflow.write_text("jobs:\n  deploy:\n    steps:\n      - uses: " + self.pin + "\n")
        (workflows / "deploy-ops.yml").write_text("jobs:\n  deploy:\n    steps:\n      - uses: " + self.pin + "\n")
        # Recommit source after inserting the platform pin, then bind caller SHA.
        subprocess.run(["git", "-C", str(source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "pin"], check=True)
        self.source_sha = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
        self.env.update(CALLER_SHA=self.source_sha, SOURCE_SHA=self.source_sha)

    def check(self, changes=None, preflight=False):
        return subprocess.run([sys.executable, str(CHECKER), "deploy/action.yml", *(["--preflight"] if preflight else [])],
                              cwd=self.root, env={**os.environ, **self.env, **(changes or {})}, capture_output=True, text=True)

    def test_registered_caller_and_denials(self):
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.check(preflight=True).returncode, 0)
        # No host: the action rolls out to every registered host (scripts/rollout.py).
        self.assertEqual(self.check({"HOST": ""}).returncode, 0)
        for changes in ({"APP": "../mc-hub-api"}, {"HOST": "other"}, {"CALLER_REPO": "attacker/repo"},
                        {"CALLER_REF": "refs/heads/evil"}, {"ACTION_REF": "c" * 40},
                        {"SOURCE_SHA": "c" * 40}, {"CONFIG": "other.yml"},
                        {"IMAGE_REF": "ghcr.io/attacker/app@sha256:" + "b" * 64},
                        {"IMAGE_REF": "ghcr.io/thedemontuan/mc-hub-api:latest"},
                        {"OPERATION": "rollback", "COMPONENT": "invalid", "IMAGE_REF": ""}):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.check(changes, preflight=True).returncode, 0)

    def test_actual_uses_not_comment_or_duplicate(self):
        self.workflow.write_text("# " + self.pin + "\njobs:\n  deploy:\n    uses: attacker/action@" + self.platform_sha + "\n")
        self.assertNotEqual(self.check().returncode, 0)
        self.workflow.write_text("jobs:\n  deploy:\n    uses: " + self.pin + "\n    uses: attacker/action@" + self.platform_sha + "\n")
        self.assertNotEqual(self.check().returncode, 0)
        self.workflow.unlink()
        self.assertNotEqual(self.check().returncode, 0)

    def test_build_uses_reusable_workflow(self):
        pin = "TheDemonTuan/vps-deploy/.github/workflows/build-docker.yml@" + self.platform_sha
        self.workflow.write_text("jobs:\n  build:\n    uses: " + pin + "\n")
        env = {**os.environ, **self.env, "OPERATION": "build", "COMPONENT": "app", "IMAGE_REF": ""}
        result = subprocess.run([sys.executable, str(CHECKER), "build-docker.yml"], cwd=self.root,
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.workflow.write_text("# " + pin + "\njobs:\n  build:\n    uses: attacker/workflow@" + self.platform_sha + "\n")
        self.assertNotEqual(subprocess.run([sys.executable, str(CHECKER), "build-docker.yml"],
                                         cwd=self.root, env=env, capture_output=True).returncode, 0)

    def test_build_component_enrollment_and_image_scope(self):
        base = {"OPERATION": "build", "IMAGE_REF": ""}
        result = subprocess.run([sys.executable, str(CHECKER), "build-docker.yml", "--preflight"],
                                cwd=self.root, env={**os.environ, **self.env, **base, "COMPONENT": "app"},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for change in ({"COMPONENT": "invalid"}, {"COMPONENT": "anything"}, {"COMPONENT": "other"}):
            result = subprocess.run([sys.executable, str(CHECKER), "build-docker.yml", "--preflight"],
                                    cwd=self.root, env={**os.environ, **self.env, **base, **change}, capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_security_trivy_uses_reusable_workflow(self):
        pin = "TheDemonTuan/vps-deploy/.github/workflows/security-trivy.yml@" + self.platform_sha
        self.workflow.write_text("jobs:\n  security:\n    uses: " + pin + "\n")
        pass
        base_env = {k: v for k, v in self.env.items() if k not in ("ACTION_REF", "HOST")}
        env_src = {**os.environ, **base_env, "SCAN_MODE": "source", "IMAGE_REF": ""}
        self.assertEqual(subprocess.run([sys.executable, str(CHECKER), "security-trivy.yml"],
                                         cwd=self.root, env=env_src, capture_output=True).returncode, 0)
        env_img = {**os.environ, **base_env, "SCAN_MODE": "image"}
        self.assertEqual(subprocess.run([sys.executable, str(CHECKER), "security-trivy.yml"],
                                         cwd=self.root, env=env_img, capture_output=True).returncode, 0)
        env_bad_mode = {**os.environ, **base_env, "SCAN_MODE": "invalid"}
        self.assertNotEqual(subprocess.run([sys.executable, str(CHECKER), "security-trivy.yml"],
                                            cwd=self.root, env=env_bad_mode, capture_output=True).returncode, 0)
        env_bad_img = {**os.environ, **base_env, "SCAN_MODE": "image", "IMAGE_REF": "ghcr.io/other/repo@sha256:" + "a"*64}
        self.assertNotEqual(subprocess.run([sys.executable, str(CHECKER), "security-trivy.yml"],
                                            cwd=self.root, env=env_bad_img, capture_output=True).returncode, 0)
    def test_transport_validates_user_and_fingerprint(self):
        def make_mock(name, py_body):
            target = self.root / name
            target.write_text(f"#!/usr/bin/env python3\n{py_body}\n")
            target.chmod(0o700)
            if sys.platform == "win32":
                cmd = self.root / f"{name}.cmd"
                cmd.write_text(f"@\"{sys.executable}\" \"{target}\" %*\n")
        make_mock("ssh-keyscan", "print('target.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA754IShwuzQAEHyEvFSNs2b8NkkeO9SaeB2TVpNpVWw')")
        make_mock("ssh", "import json, os, sys\nopen(os.environ['SSH_CAPTURE'], 'w').write(json.dumps(sys.argv[1:]))\nknown = [a.split('=', 1)[1] for a in sys.argv if a.startswith('UserKnownHostsFile=')][0]\nopen(os.environ['SSH_CAPTURE'] + '.known', 'w').write(open(known).read())\nprint(json.dumps({'status':'complete','healthy':True,'image':'fixture','configured_generation':'fixture','active':'blue','draining':[]}))")
        captured = self.root / "ssh-argv"
        summary = self.root / "summary"
        key = self.root / "key"
        key.write_text("fixture-only")
        key.chmod(0o600)
        bad_env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                   "DEPLOY_HOST": "target.example", "DEPLOY_PORT": "22", "DEPLOY_USER": "attacker",
                   "DEPLOY_KEY_FILE": str(key), "GITHUB_STEP_SUMMARY": str(summary), "SSH_CAPTURE": str(captured)}
        res_bad = subprocess.run([sys.executable, str(ROOT / "scripts/ssh-request.py"),
                                  "--app", "mc-hub-api", "--host", "n1-oci-sin1-arm-4c24g", "--operation", "status",
                                  "--source-sha", self.source_sha, "--platform-ref", self.platform_sha,
                                  "--config", self.caller["config"], "--request-id", "fixture-status"],
                                 cwd=self.root / "source", env=bad_env, capture_output=True, text=True)
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertIn("invalid DEPLOY_USER", res_bad.stderr)

        good_env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    "DEPLOY_HOST": "target.example", "DEPLOY_PORT": "22", "DEPLOY_USER": "deploy-mc-hub-api",
                    "DEPLOY_KEY_FILE": str(key), "GITHUB_STEP_SUMMARY": str(summary), "SSH_CAPTURE": str(captured)}
        res_good = subprocess.run([sys.executable, str(ROOT / "scripts/ssh-request.py"),
                                   "--app", "mc-hub-api", "--host", "n1-oci-sin1-arm-4c24g", "--operation", "status",
                                   "--source-sha", self.source_sha, "--platform-ref", self.platform_sha,
                                   "--config", self.caller["config"], "--request-id", "fixture-status"],
                                  cwd=self.root / "source", env=good_env, capture_output=True, text=True)
        self.assertEqual(res_good.returncode, 0, res_good.stderr)
        import json
        argv = json.loads(captured.read_text())
        self.assertIn("deploy-mc-hub-api@target.example", argv)
        self.assertIn("GlobalKnownHostsFile=/dev/null", argv)
        self.assertIn("ClearAllForwardings=yes", argv)
        self.assertIn("ForwardAgent=no", argv)
        self.assertNotIn("attacker", argv)

        # n1 pins ssh.host_key: a different key from a scan is never trusted.
        make_mock("ssh-keyscan", "print('target.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP//////////////////////////////////////////')")
        res_mitm = subprocess.run([sys.executable, str(ROOT / "scripts/ssh-request.py"),
                                   "--app", "mc-hub-api", "--host", "n1-oci-sin1-arm-4c24g", "--operation", "status",
                                   "--source-sha", self.source_sha, "--platform-ref", self.platform_sha,
                                   "--config", self.caller["config"], "--request-id", "fixture-status"],
                                  cwd=self.root / "source", env=good_env, capture_output=True, text=True)
        self.assertEqual(res_mitm.returncode, 0, res_mitm.stderr)
        known = pathlib.Path(str(captured) + ".known").read_text()
        self.assertIn("AAAAC3NzaC1lZDI1NTE5AAAAIA754IShwuzQAEHyEvFSNs2b8NkkeO9SaeB2TVpNpVWw", known)
        self.assertNotIn("AAAAIP///", known)


class VerifyTransport(unittest.TestCase):
    def test_verify_is_one_status_shaped_call_without_platform_check_or_summary_row(self):
        import importlib.util
        import io
        import json
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from unittest import mock
        spec = importlib.util.spec_from_file_location("ssh_request", ROOT / "scripts/ssh-request.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        answer = {"status": "complete", "healthy": True, "platform_ref": "c" * 40,
                  "verify": {"samples": {"/": [[200, 5]]}, "counters": None}}
        seen = []

        def run(ssh, input, timeout, **_):
            seen.append((json.loads(input), timeout))
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer), stderr="")
        args = SimpleNamespace(operation="verify", app="mc-hub", request_id="r-verify-1", platform_ref="a" * 40,
                               source_sha="b" * 40, image="")
        payload = {"version": 1, "op": "verify", "app": "mc-hub", "request_id": "r-verify-1"}
        with tempfile.TemporaryDirectory() as name, redirect_stdout(io.StringIO()) as out, \
                mock.patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(pathlib.Path(name) / "summary")), \
                mock.patch.object(module.subprocess, "run", side_effect=run):
            module.dispatch(args, payload, ["ssh"])
            self.assertFalse((pathlib.Path(name) / "summary").exists())
        # Worst case on the node: 6 paths x 3 samples x 5 s.
        self.assertEqual(seen, [(payload, 120)])
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["verify"], answer["verify"])

if __name__ == "__main__":
    unittest.main()
