"""scripts/new-app.py against copies of this repository, checked by the engine's own validators."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "scripts/new-app.py"
CHECKER = ROOT / "scripts/check-caller.py"
sys.path.insert(0, str(ROOT / "lib"))
import route  # noqa: E402
from core import app_registration, host_registration  # noqa: E402

N1, N2, N3 = "n1-oci-sin1-arm-4c24g", "n2-oci-sin2-arm-4c24g", "n3-vhs-buf-x86-4c16g"
DOMAIN = "webtpl.example.test"
ARGS = {"--app": "webtpl", "--repo": "Example-Org/webtpl", "--domain": DOMAIN, "--port": "8080",
        "--health": "/healthz", "--host": N1, "--data": "stateless"}
GENERATION = "0123456789abcdef0123456789abcdef"
BINDING = {"api_host": DOMAIN, "dashboard_host": "", "dashboard_alias_host": "", "work_dir": "/opt/webtpl",
           "compose_project": "webtpl", "edge_network": "edge-webtpl", "route_name": "webtpl.yml"}
# Directions that write on a node or start a first enrollment.
ENROLLMENT = ("docker network create", "docker compose", "adapter.sh blue", "mkdir", "install -", "install.sh --app",
              "deployctl adopt", "systemctl enable", "docker login", "ssh-keygen", "edge_extra_networks", "tunnel_ingress")
# Stands in for a node command: logs its argv, prints $FAKE_<NAME>_OUT, exits $FAKE_<NAME>_RC.
FAKE = """#!{python}
import json, os, sys
name = os.path.basename(sys.argv[0])
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps([name, *sys.argv[1:]]) + "\\n")
sys.stdout.write(os.environ.get("FAKE_" + name.upper() + "_OUT", ""))
sys.exit(int(os.environ.get("FAKE_" + name.upper() + "_RC", "0")))
"""


def tree(root):
    """Every file's bytes: any write, anywhere, changes it."""
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(root).parts}


def sections(stdout):
    """The app-repository files the generator prints, by path."""
    return dict(re.findall(r"^==> (\S+) <==\n(.*?)(?=^==> |\Z)", stdout, re.M | re.S))


def commit(directory):
    for argv in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"]):
        subprocess.run(["git", "-C", str(directory), *argv], check=True)
    return subprocess.check_output(["git", "-C", str(directory), "rev-parse", "HEAD"], text=True).strip()


class NewApp(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = pathlib.Path(temporary.name)
        # check-caller.py reads the platform from ./platform and the caller from ./source.
        self.root = self.work / "platform"
        for area in ("registry", "hosts", "apps"):
            shutil.copytree(ROOT / area, self.root / area)
        self.pristine = tree(self.root)

    def generate(self, *extra, **changes):
        options = {**ARGS, **changes}
        argv = [item for key, value in options.items() if value is not None for item in (key, value)]
        return subprocess.run([sys.executable, str(GENERATOR), "--root", str(self.root), *argv, *extra],
                              capture_output=True, text=True, timeout=60)

    def generated(self, *extra, **changes):
        result = self.generate(*extra, **changes)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def assertRefused(self, result, before, code=None):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        # The generator's own refusal or argument error, not a crash.
        self.assertRegex(result.stderr, r"(?m)^(refused|usage): ")
        if code:
            self.assertIn(code, result.stderr)
        self.assertEqual(tree(self.root), before)

    def test_generates_registry_that_core_accepts(self):
        self.assertIn("written: registry/webtpl.yml", self.generated().stdout)
        registration = app_registration(self.root, "webtpl")
        self.assertEqual(registration["manifest"], {
            "version": 1, "app": "webtpl", "strategy": "blue-green", "image": "ghcr.io/example-org/webtpl",
            "platform": "linux/arm64", "runtime": {"port": 8080},
            "health": {"path": "/healthz", "timeout_seconds": 60}, "route": {"timeout_seconds": 30}})
        self.assertEqual(registration["runtime"], {"allowed_env": [], "required_env": []})
        self.assertEqual(registration["route"]["required_middlewares"], ["deny-internal", "tunnel-only"])
        self.assertEqual(registration["image_access"], "private")
        self.assertEqual((registration["host"], registration["caller"]["repository"]), (N1, "Example-Org/webtpl"))
        self.assertNotIn("balance", registration)
        self.assertNotIn("replica_hosts", registration)
        apps = host_registration(self.root, N1)["apps"]
        self.assertEqual(apps.pop("webtpl"), BINDING)
        self.assertEqual(apps, host_registration(ROOT, N1)["apps"])

    def test_adapter_output_accepted_by_route_state(self):
        self.generated()
        registration = app_registration(self.root, "webtpl")
        adapter = self.root / "apps/webtpl/adapter.sh"

        def render(*argv):
            return subprocess.run(["bash", str(adapter), *argv], capture_output=True)
        profile = {"app": "webtpl", "registration": registration}
        for slot in ("blue", "green"):
            raw = render(slot, GENERATION, "", "", DOMAIN).stdout
            self.assertEqual(route.route_state(raw, profile), (slot, GENERATION))
        routers = yaml.safe_load(raw)["http"]["routers"]
        used = {name for router in routers.values() for name in router["middlewares"]}
        self.assertLessEqual(set(registration["route"]["required_middlewares"]), used)
        self.assertTrue(all("Host(`" + DOMAIN + "`)" in router["rule"] for router in routers.values()))
        for argv in (("blue", GENERATION, "dash.example.test", "", DOMAIN), ("blue", GENERATION, "", "old.example.test", DOMAIN),
                     ("blue", GENERATION, "", "", "bad host"), ("blue", GENERATION, "", "", "`) || Host(`x.y"),
                     ("purple", GENERATION, "", "", DOMAIN), ("blue", "g" * 32, "", "", DOMAIN)):
            with self.subTest(argv=argv):
                self.assertEqual(render(*argv).returncode, 2)

    def test_compose_is_stateless_blue_green(self):
        self.generated()
        compose = yaml.safe_load((self.root / "apps/webtpl/docker-compose.prod.yml").read_text())
        self.assertEqual(set(compose["services"]), {"webtpl-blue", "webtpl-green"})
        for slot in ("blue", "green"):
            service = compose["services"]["webtpl-" + slot]
            with self.subTest(slot=slot):
                self.assertEqual(service["container_name"], "webtpl-" + slot)
                self.assertNotIn("ports", service)
                self.assertNotIn("volumes", service)
                self.assertEqual(service["networks"], ["edge"])
                self.assertEqual(service["expose"], ["8080"])
                self.assertEqual(service["environment"], {"DEPLOY_SLOT": slot, "PORT": "8080"})
                self.assertTrue(service["image"].startswith("${IMAGE_REF:?"))
        self.assertNotIn("volumes", compose)
        self.assertTrue(compose["networks"]["edge"]["external"])
        self.assertTrue(compose["networks"]["edge"]["name"].startswith("${EDGE_NETWORK:?"))

    def test_rerun_same_args_is_noop(self):
        self.generated()
        before = tree(self.root)
        result = self.generated()
        self.assertIn("unchanged: registry/webtpl.yml", result.stdout)
        self.assertNotIn("written:", result.stdout)
        self.assertEqual(tree(self.root), before)

    def test_rerun_different_args_refuses_without_writing(self):
        self.generated()
        before = tree(self.root)
        for change in ({"--port": "9090"}, {"--health": "/ready"}, {"--domain": "other.example.test"},
                       {"--repo": "Other/webtpl"}, {"--host": N2}):
            with self.subTest(change=change):
                self.assertRefused(self.generate(**change), before)

    def test_domain_collision_writes_nothing(self):
        # thedemontuan.dev is mc-hub's site on n1, tuannguyenviet.site its alias.
        for domain in ("thedemontuan.dev", "tuannguyenviet.site"):
            with self.subTest(domain=domain):
                self.assertRefused(self.generate(**{"--domain": domain}), self.pristine, "RESOURCE_COLLISION")
        self.assertRefused(self.generate(**{"--app": "mc-hub"}), self.pristine)

    def test_refuses_non_stateless(self):
        self.assertRefused(self.generate(**{"--data": "stateful"}), self.pristine)
        self.assertRefused(self.generate(**{"--data": None}), self.pristine)

    def test_refuses_malformed_input(self):
        for change in ({"--app": "Web_Tpl"}, {"--repo": "no-owner"}, {"--domain": "Webtpl.example.test"},
                       {"--domain": "nodot"}, {"--domain": "a.test`) || Host(`b.test"}, {"--port": "0"},
                       {"--port": "65536"}, {"--health": "healthz"}, {"--health": "/a/../b"},
                       {"--health": "/a b"}, {"--host": "n9-missing"}):
            with self.subTest(change=change):
                self.assertRefused(self.generate(**change), self.pristine)
        self.assertRefused(self.generate("--replica-host", "n9-missing"), self.pristine)
        self.assertRefused(self.generate("--replica-host", N1), self.pristine)

    def test_replica_host_adds_binding_only_to_new_host(self):
        self.generated()
        n1 = (self.root / "hosts" / (N1 + ".yml")).read_bytes()
        result = self.generated("--replica-host", N2)
        self.assertIn("written: hosts/" + N2 + ".yml", result.stdout)
        self.assertIn("unchanged: hosts/" + N1 + ".yml", result.stdout)
        self.assertEqual(app_registration(self.root, "webtpl")["replica_hosts"], [N2])
        apps = host_registration(self.root, N2)["apps"]
        self.assertEqual(apps.pop("webtpl"), BINDING)
        self.assertEqual(apps, host_registration(ROOT, N2)["apps"])
        self.assertEqual((self.root / "hosts" / (N1 + ".yml")).read_bytes(), n1)
        # Same arguments again change nothing; a re-run never drops a host it added.
        before = tree(self.root)
        self.assertNotIn("written:", self.generated("--replica-host", N2).stdout)
        self.assertRefused(self.generate(), before)
        self.assertEqual(tree(self.root), before)

    def test_printed_manifest_and_caller_pass_the_platform_caller_check(self):
        self.generated()
        platform_sha = commit(self.root)
        printed = sections(self.generated("--platform-ref", platform_sha).stdout)
        source = self.work / "source"
        for name in (".deploy/app.yml", ".github/workflows/deploy.yml"):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(printed[name])
        source_sha = commit(source)
        image = "ghcr.io/example-org/webtpl@sha256:" + "b" * 64
        env = {**os.environ, "APP": "webtpl", "CALLER_REPO": "Example-Org/webtpl", "CALLER_REF": "refs/heads/main",
               "CALLER_SHA": source_sha, "SOURCE_SHA": source_sha, "PLATFORM_REF": platform_sha,
               "ACTION_REF": platform_sha, "CONFIG": ".deploy/app.yml", "COMPONENT": "app"}
        for workflow, extra in (("build-docker.yml", {"OPERATION": "build", "IMAGE_REF": ""}),
                                ("security-trivy.yml", {"SCAN_MODE": "image", "IMAGE_REF": image}),
                                ("deploy/action.yml", {"OPERATION": "deploy", "IMAGE_REF": image})):
            with self.subTest(workflow=workflow):
                checked = subprocess.run([sys.executable, str(CHECKER), workflow], cwd=self.work,
                                         env={**env, **extra}, capture_output=True, text=True, timeout=60)
                self.assertEqual(checked.returncode, 0, checked.stderr)
        caller = printed[".github/workflows/deploy.yml"]
        jobs = yaml.safe_load(caller)["jobs"]
        # Nothing deploys before the scan of the image passes.
        self.assertEqual(sorted(jobs["deploy"]["needs"]), ["build", "scan"])
        self.assertEqual(jobs["scan"]["needs"], "build")
        self.assertEqual(set(re.findall(r"TheDemonTuan/vps-deploy/\S+@(\S+)", caller)), {platform_sha})
        self.assertEqual(set(re.findall(r"platform-ref: (\S+)", caller)), {platform_sha})

    def test_scan_covers_every_platform_the_build_publishes(self):
        # n3 is linux/amd64, the manifest linux/arm64: the build publishes both, so both are scanned.
        printed = sections(self.generated("--platform-ref", "c" * 40, **{"--host": N3}).stdout)
        matrix = yaml.safe_load(printed[".github/workflows/deploy.yml"])["jobs"]["scan"]["strategy"]["matrix"]
        self.assertEqual([item["platform"] for item in matrix["include"]], ["linux/amd64", "linux/arm64"])

    def test_caller_needs_a_full_platform_sha(self):
        self.assertNotIn(".github/workflows/deploy.yml", sections(self.generated().stdout))
        before = tree(self.root)
        for ref in ("main", "c" * 39, "C" * 40):
            with self.subTest(ref=ref):
                self.assertRefused(self.generate("--platform-ref", ref), before)

    def test_checklist_orders_owner_steps(self):
        stdout = self.generated().stdout
        dynamic = host_registration(ROOT, N1)["traefik"]["dynamic_dir"]
        position = 0
        # Ingress before the node; the read-only inventory before any node write; the network before
        # the edge role that joins it; adopt before the key's identity check and the drain timer.
        for step in ("OWNER", 'cloudflare-infra: expect "no changes"', "edge-lb: unbalanced app, no Worker change",
                     "ssh-keygen -t ed25519", "skip_deploy: true", "cloudflare/tofu", "tunnel_ingress",
                     f'bash node-inventory.sh "{dynamic}"', "FRESH", "docker network create edge-webtpl",
                     "edge_extra_networks", "mkdir -m 0700 /opt/webtpl /etc/vps-deploy/apps/webtpl",
                     "set -o noclobber; bash apps/webtpl/adapter.sh blue", "install.sh --check", "install.sh --app webtpl",
                     "deployctl adopt --app webtpl --strict", '"op":"status","app":"webtpl"', "APP_BINDING_MISMATCH",
                     "vps-deploy-drain@webtpl.timer"):
            found = stdout.find(step, position)
            self.assertNotEqual(found, -1, step)
            position = found + len(step)
        self.assertNotIn("install -d", stdout)  # would chmod a directory that already exists
        # The image contract the engine checks, the key's two halves, the static scan matrix.
        for text in ("$PORT", "1000:1000", "read-only root", "wget", "Cache-Control", "no-store", '"ok": true',
                     "deployment_slot", "instance_id", "active_requests_known", "SIGTERM", "deploy-webtpl.pub",
                     "DEPLOY_SSH_KEY", "deployment branch main", "scan matrix is static"):
            self.assertIn(text, stdout)

    def test_rerun_gives_bound_hosts_only_upgrade_guidance(self):
        self.generated()
        for extra in ((), ("--platform-ref", "c" * 40)):
            with self.subTest(extra=extra):
                stdout = self.generated(*extra).stdout
                # Git says the binding exists, not that the node is enrolled: nothing to bootstrap from it.
                for step in ENROLLMENT + ("node-inventory.sh",):
                    self.assertNotIn(step, stdout)
                self.assertIn("deployctl status --app webtpl --strict", stdout)
                self.assertIn('install/README.md "Upgrade registered app"', stdout)

    def test_replica_is_a_withheld_offline_proposal(self):
        fresh = self.work / "fresh"
        shutil.copytree(self.root, fresh)
        self.generated()
        # Added to an onboarded app, or proposed with the app itself: nothing deploys anywhere.
        for root in (self.root, fresh):
            with self.subTest(root=root.name):
                stdout = self.generated("--replica-host", N2, "--platform-ref", "c" * 40, "--root", str(root)).stdout
                self.assertIn("written: hosts/" + N2 + ".yml", stdout)
                printed = sections(stdout)
                self.assertNotIn(".github/workflows/deploy.yml", printed)  # no caller re-pin
                self.assertIn("node-inventory.sh", printed)
                for step in ENROLLMENT:
                    self.assertNotIn(step, stdout)
                for text in ("an offline proposal, not a deployable state", "Do not merge", "X-Edge-Node",
                             '"Balance another app"', "cloudflare/tofu", "re-pin", "rollout", "before adopt", "by adopt",
                             "no production change"):
                    self.assertIn(text, stdout)

    def test_node_inventory_is_read_only_and_only_fresh_passes(self):
        app = "inv" + os.urandom(4).hex()  # names nothing on this machine
        domain = app + ".example.test"
        script = self.work / "node-inventory.sh"
        script.write_text(sections(self.generated(**{"--app": app, "--domain": domain}).stdout)["node-inventory.sh"])
        fakes, log, dynamic = self.work / "bin", self.work / "calls", self.work / "dynamic"
        fakes.mkdir()
        dynamic.mkdir()
        for name in ("docker", "systemctl", "id"):
            (fakes / name).write_text(FAKE.format(python=sys.executable))
            (fakes / name).chmod(0o755)
        (dynamic / "other.yml").write_text("http: {}\n")

        def run(directory=dynamic, **fake):
            env = {**os.environ, "PATH": f"{fakes}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_ID_OUT": "0\n", **fake}
            return subprocess.run(["bash", str(script), str(directory)], env=env, capture_output=True, text=True, timeout=60)
        result = run()
        self.assertEqual((result.returncode, result.stdout), (0, "FRESH\n"), result.stderr)
        for line, fake in ((f"network edge-{app}", {"FAKE_DOCKER_OUT": f"edge-{app}\n"}),
                           (f"container {app}-green", {"FAKE_DOCKER_OUT": f"{app}-green {app}\n"}),
                           (f"compose-project {app}", {"FAKE_DOCKER_OUT": f"other-name {app}\n"}),
                           (f"volume {app}-data", {"FAKE_DOCKER_OUT": f"{app}-data\n"}),
                           (f"unit vps-deploy-drain@{app}.timer", {"FAKE_SYSTEMCTL_OUT": f"vps-deploy-drain@{app}.timer loaded inactive dead\n"})):
            with self.subTest(present=line):
                result = run(**fake)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("PRESENT " + line, result.stdout)
                self.assertTrue(result.stdout.endswith("\nNOT FRESH\n"), result.stdout)
        for name, content, line in (("other.yml", f'rule: "Host(`{domain}`)"\n', f"route-domain {dynamic}/other.yml"),
                                    (app + ".yml", "", f"path {dynamic}/{app}.yml")):
            with self.subTest(present=line):
                original = (dynamic / name).read_text() if (dynamic / name).exists() else None
                (dynamic / name).write_text(content)
                result = run()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("PRESENT " + line, result.stdout)
                (dynamic / name).write_text(original) if original is not None else (dynamic / name).unlink()
        # Anything it cannot see is not fresh either.
        for directory, fake in ((dynamic, {"FAKE_DOCKER_RC": "1"}), (dynamic, {"FAKE_SYSTEMCTL_RC": "1"}),
                                (dynamic, {"FAKE_ID_OUT": "1000\n"}), (self.work / "missing", {})):
            with self.subTest(unknown=(directory.name, fake)):
                result = run(directory, **fake)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertTrue(result.stdout.endswith("UNKNOWN\n"), result.stdout)
        # It only lists.
        for call in map(json.loads, log.read_text().splitlines()):
            with self.subTest(call=call):
                self.assertTrue(call[:2] == ["docker", "ps"] or call[:3] in (["docker", "network", "ls"], ["docker", "volume", "ls"])
                                or call[:2] == ["systemctl", "list-units"] or call == ["id", "-u"])

    def test_route_removal_procedure_rechecks_state_and_ownership_under_lock(self):
        self.generated()
        section = (ROOT / "platform/README.md").read_text().split("## Remove an app's route from one node\n", 1)[1].split("\n## ", 1)[0]
        procedure = re.findall(r"```sh\n(.*?)```", section, re.S)[0]
        self.assertRegex(procedure, r'flock -x "/run/lock/vps-deploy/\$APP@operation\.lock" flock -x /run/lock/vps-deploy/traefik\.lock \\\n\s*python3 - ')
        node, sha = self.work / "node", "d" * 40
        for real in ("/var/lib/vps-deploy/", "/etc/vps-deploy/", "/run/lock/vps-deploy/", "/opt/vps-deploy/"):
            self.assertIn(real, procedure)
            procedure = procedure.replace(real, f"{node}{real}")
        adapter = node / "opt/vps-deploy/releases" / sha / "apps/webtpl/adapter.sh"
        config, state_dir, dynamic = (node / "etc/vps-deploy/apps/webtpl", node / "var/lib/vps-deploy/apps/webtpl",
                                      node / "dynamic")
        for directory in (adapter.parent, config, state_dir, dynamic, node / "run/lock/vps-deploy"):
            directory.mkdir(parents=True)
        shutil.copy(self.root / "apps/webtpl/adapter.sh", adapter)
        (config / "host.json").write_text(json.dumps({**BINDING, "platform_ref": sha, "dynamic_dir": str(dynamic)}))
        state = {"version": 1, "revision": 3, "active": {"slot": "green"}, "previous": {"slot": "blue"},
                 "generation": GENERATION, "operation": None, "draining": None}
        live = dynamic / "webtpl.yml"
        rendered = subprocess.run(["bash", str(adapter), "green", GENERATION, "", "", DOMAIN], capture_output=True, check=True).stdout

        def route(action, **changes):
            (state_dir / "state.json").write_text(json.dumps({**state, **changes}))
            return subprocess.run(["bash", "-c", procedure + 'route "$1"', "procedure", action], env={**os.environ, "APP": "webtpl"},
                                  capture_output=True, text=True, timeout=60)
        pending = ({"operation": {"request_id": "r1", "phase": "publishing"}}, {"draining": "blue"})
        for content, changes in [(rendered, change) for change in pending] + [(rendered.replace(b"green", b"blue"), {})]:
            with self.subTest(refused=changes or "changed route"):
                live.write_bytes(content)
                self.assertNotEqual(route("remove", **changes).returncode, 0)
                self.assertEqual(live.read_bytes(), content)
        live.write_bytes(rendered)
        self.assertEqual(route("remove").returncode, 0)
        self.assertFalse(live.exists())
        self.assertNotEqual(route("remove").returncode, 0)
        for changes in pending:
            self.assertNotEqual(route("restore", **changes).returncode, 0)
            self.assertFalse(live.exists())
        restored = route("restore")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual((live.read_bytes(), live.stat().st_mode & 0o777), (rendered, 0o644))
        self.assertEqual(sorted(path.name for path in dynamic.iterdir()), ["webtpl.yml"])
        live.write_bytes(b"# someone else's\n")
        self.assertNotEqual(route("restore").returncode, 0)  # never over an existing route
        self.assertEqual(live.read_bytes(), b"# someone else's\n")


if __name__ == "__main__":
    unittest.main()
