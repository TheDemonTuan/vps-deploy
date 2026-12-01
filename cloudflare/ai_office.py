#!/usr/bin/env python3
"""Publish AI Office (TheDemonTuan/ai-office) on office.thedemontuan.dev from its checked CI artifact.

The artifact carries only the compiled Worker and its static assets; the Worker's configuration
(Durable Object, route, the collector's and taps' public keys) is ai-office.json here, applied by
`wrangler deploy`, so the first publish creates the Worker and its Durable Object. No rollback
mode: a failed check after a deploy restores the version that served before it.
"""
import argparse
import base64
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from uptimeflare import Cloudflare, DeployError, SHA_RE, UUID_RE, release_sha

HERE = Path(__file__).resolve().parent
WORKER = "ai-office"
HOST = "office.thedemontuan.dev"
MANIFEST = {"app": "ai-office", "source_repository": "TheDemonTuan/ai-office"}
FORBIDDEN = {".map", ".ts", ".key", ".pem", ".tf", ".tfstate"}
UA = "vps-deploy-ai-office/1"


def live(api):
    """(version id, source SHA) serving now, or None before the first deploy."""
    try:
        result = api.request(f"/workers/scripts/{WORKER}/deployments?per_page=1")
    except DeployError as exc:
        if "HTTP 404" in str(exc):
            return None
        raise
    deployments = result.get("deployments", [])
    if not deployments:
        return None
    versions = deployments[0].get("versions", [])
    if len(versions) != 1 or versions[0].get("percentage") != 100 or not UUID_RE.fullmatch(versions[0].get("version_id", "")):
        raise DeployError("Refusing a gradual or malformed ai-office deployment")
    version_id = versions[0]["version_id"]
    return version_id, release_sha(api.version(WORKER, version_id))


def validate_artifact(root, sha):
    if json.loads((root / "manifest.json").read_text(encoding="utf-8")) != {**MANIFEST, "source_sha": sha}:
        raise DeployError("Artifact manifest does not match the trusted ai-office source")
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        name = relative.as_posix()
        if path.is_symlink():
            raise DeployError("Artifact contains a symlink")
        if path.is_dir() or name in {"manifest.json", "SHA256SUMS", "worker/index.js"}:
            continue
        if not path.is_file() or not name.startswith("public/") or any(c in name for c in "\n\r\\"):
            raise DeployError("Artifact contains files outside the Worker and its assets")
        if path.suffix in FORBIDDEN or path.name.startswith("wrangler.") or any(part.startswith(".env") for part in relative.parts):
            raise DeployError("Source or private data is not a deployable asset")
        if path.stat().st_size > 25 * 1024 * 1024:
            raise DeployError("Asset exceeds the Cloudflare upload limit")
    for name in ("worker/index.js", "public/index.html"):
        if not (root / name).is_file() or not (root / name).stat().st_size:
            raise DeployError(f"Missing compiled artifact component: {name}")


def deploy(root, sha, work):
    shutil.copyfile(root / "worker/index.js", work / "index.js")
    shutil.copytree(root / "public", work / "public")
    config = json.loads((HERE / "ai-office.json").read_text(encoding="utf-8"))
    config["vars"]["RELEASE_SHA"] = sha
    (work / "wrangler.json").write_text(json.dumps(config), encoding="utf-8")
    wrangler = Path(os.environ.get("WRANGLER_BIN", str(HERE / "node_modules/wrangler/bin/wrangler.js"))).resolve()
    # An operator-provided central tool, never a path from the artifact.
    if not wrangler.is_file() or wrangler.is_relative_to(root):
        raise DeployError("Trusted central Wrangler installation is required")
    command = ["bun", str(wrangler), "deploy", "--config", str(work / "wrangler.json"), "--no-bundle",
               "--tag", sha, "--message", "central ai-office " + sha]
    env = dict(os.environ, CI="true", NO_COLOR="1", WRANGLER_SEND_METRICS="false")
    try:
        result = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True, timeout=300, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise DeployError("Worker deploy failed to run") from None
    if result.returncode:
        # Wrangler's output can hold API responses: only its error codes leave this process.
        codes = sorted(set(re.findall(r"\[code: (\d+)\]", result.stdout + result.stderr)))
        raise DeployError(f"Worker deploy failed (exit {result.returncode}{'; codes ' + ','.join(codes) if codes else ''})")


def get(path):
    request = urllib.request.Request(f"https://{HOST}{path}", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.headers.get_content_type(), response.headers.get("Cache-Control", ""), response.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        return exc.code, "", "", b""
    except (OSError, ValueError):
        return 0, "", "", b""


def websocket(origin):
    """Status of a WebSocket handshake on the live feed (101 when accepted)."""
    connection = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        connection.request("GET", "/api/live", headers={
            "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(), "Origin": origin, "User-Agent": UA})
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        connection.close()


def smoke(sha, timeout=90):
    deadline = time.monotonic() + timeout
    while True:
        status, mime, cache, body = get("/__release?smoke=" + sha)
        if status == 200 and mime == "text/plain" and body == (sha + "\n").encode() and "no-store" in cache:
            break
        if time.monotonic() >= deadline:
            raise DeployError(f"Public release identity did not converge (HTTP {status})")
        time.sleep(3)
    status, mime, _, body = get("/")
    if status != 200 or mime != "text/html" or b"<title>AI Office</title>" not in body:
        raise DeployError(f"Public page readiness failed (HTTP {status})")
    viewer, stranger = websocket(f"https://{HOST}"), websocket("https://example.com")
    if viewer != 101 or stranger != 403:
        raise DeployError(f"Live feed readiness failed (viewer {viewer}, foreign origin {stranger})")
    return {"http": "passed", "live_feed": "passed", "sha": sha}


def execute(api, root, sha, mode, summary):
    before = live(api)
    summary.update(app=WORKER, source_sha=sha, mode=mode, status="pending",
                   before=before and {"version_id": before[0], "source_sha": before[1]})
    if mode == "check":
        if before is None or before[1] is None:
            raise DeployError("ai-office has no tagged deployment to check")
        summary.update(verification=smoke(before[1], timeout=15), status="checked_no_mutation")
        return
    validate_artifact(root, sha)
    if before and before[1] == sha:
        summary.update(verification=smoke(sha, timeout=15), status="already_current")
        return
    with tempfile.TemporaryDirectory(prefix="ai-office-") as temp:
        work = Path(temp)
        os.chmod(work, 0o700)
        deploy(root, sha, work)
    after = live(api)
    if after is None or after[1] != sha:
        raise DeployError("The serving version does not carry the expected source SHA")
    summary["after"] = {"version_id": after[0]}
    try:
        summary["verification"] = smoke(sha)
    except DeployError:
        if before:
            api.deploy(WORKER, before[0], "central ai-office restore " + before[0])
            summary["restored"] = before[0]
        raise
    summary["status"] = "success"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--mode", choices=("publish", "check"), required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    summary = {"app": WORKER, "status": "failed"}
    code = 0
    try:
        if args.mode != "check" and not SHA_RE.fullmatch(args.sha):
            raise DeployError("Expected full lowercase source SHA")
        api = Cloudflare(os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""), os.environ.get("CLOUDFLARE_API_TOKEN", ""))
        execute(api, args.root.resolve(), args.sha, args.mode, summary)
    except Exception as exc:
        summary["status"] = "failed"
        summary["error"] = str(exc) if isinstance(exc, DeployError) else "Adapter failed; no sensitive exception details emitted"
        code = 1
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(summary, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    raise SystemExit(code)


if __name__ == "__main__":
    main()
