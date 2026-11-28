"""hermes-render: heavy renders of the Hermes video agents (n3), run on Modal.

The agents' `render` command (render.py) sends a job here when n3 is busy or the video is heavy:
its input files go to R2 bucket hermes-render under <id>/in/, the job runs in a fresh container,
and every file the command creates or changes comes back under <id>/out/. ffmpeg runs without
asking; any other command only after the user agreed in chat (render.py --approved). The
workspace's usage limit on Modal is the hard cap on what this can cost. CPU only: Modal runs GPU
functions only for a workspace with a payment method.
Deploy from the workstation (Modal API token in ~/.modal.toml, platform/README.md "Hermes agents"):
    modal deploy platform/hermes/render/app.py
Secret hermes-render-r2 (modal secret create --from-dotenv): R2_ENDPOINT, R2_ACCESS_KEY_ID,
R2_SECRET_ACCESS_KEY of account token hermes-render-modal (objects of hermes-render only).
The web endpoint needs a Modal proxy token (Settings, Proxy tokens): what the agents hold.
"""

import modal

BUCKET = "hermes-render"
# The same build as the agents' image (nousresearch/hermes-agent v0.23.4: ffmpeg n9.0.1-11-ge47273f4d9),
# so a command behaves the same here and on n3.
FFMPEG = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-08-31-13-27/"
    "ffmpeg-n9.0.1-11-ge47273f4d9-linux64-gpl-9.0.tar.xz"
)
FFMPEG_SHA256 = "182c1b509720e939bb47bfb47dc29cc0c298640401128e3dce8627d10707eb5a"

image = (
    modal.Image.debian_slim(python_version="3.12")
    # DejaVu: the agents' only fonts, the default for burned-in subtitles.
    .apt_install("ca-certificates", "curl", "xz-utils", "fontconfig", "fonts-dejavu-core")
    .run_commands(
        f"curl -fsSL -o /tmp/ff.tar.xz {FFMPEG}",
        f"echo '{FFMPEG_SHA256}  /tmp/ff.tar.xz' | sha256sum -c -",
        "tar -xJf /tmp/ff.tar.xz -C /tmp && cp /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /usr/local/bin/"
        " && rm -rf /tmp/ff.tar.xz /tmp/ffmpeg-*",
    )
    .pip_install("boto3==1.44.13", "fastapi[standard]==0.165.0")
)
app = modal.App("hermes-render", image=image)
r2 = modal.Secret.from_name("hermes-render-r2")


def _run(job: dict) -> dict:
    import os
    import pathlib
    import shutil
    import subprocess
    import time

    import boto3

    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
    )
    root = pathlib.Path("/tmp/job") / job["id"]

    def inside(rel: str) -> pathlib.Path:
        p = (root / rel).resolve()
        if not p.is_relative_to(root) or p == root:
            raise ValueError(f"path outside the job: {rel!r}")
        return p

    root.mkdir(parents=True)
    root = root.resolve()
    try:
        for rel in job["inputs"]:
            p = inside(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(BUCKET, f"{job['id']}/in/{rel}", str(p))
        for rel in job["dirs"]:
            inside(rel).mkdir(parents=True, exist_ok=True)
        before = {p: (st.st_size, st.st_mtime_ns) for p in root.rglob("*") if p.is_file() and (st := p.stat())}
        start = time.monotonic()
        try:
            r = subprocess.run(job["argv"], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=job["timeout"])
            code, log = r.returncode, r.stdout
        except subprocess.TimeoutExpired as e:
            code, log = 124, (e.output or b"") + f"\n[render] stopped after {job['timeout']} s".encode()
        seconds = round(time.monotonic() - start, 1)
        outputs = []
        for p in sorted(root.rglob("*")):
            if p.is_file() and before.get(p) != ((st := p.stat()).st_size, st.st_mtime_ns):
                rel = p.relative_to(root).as_posix()
                s3.upload_file(str(p), BUCKET, f"{job['id']}/out/{rel}")
                outputs.append(rel)
        # ffmpeg redraws its progress line with \r: keep the last state of each line.
        text = "\n".join(line.rsplit("\r", 1)[-1] for line in log.decode(errors="replace").splitlines())
        return {"code": code, "seconds": seconds, "outputs": outputs, "log": text[-6000:]}
    finally:
        shutil.rmtree(root, ignore_errors=True)


# CPU: 8 physical cores (16 vCPU, 4x n3); billed for the larger of what is reserved and used, so
# memory reserves 2 GiB and may grow to 16. Two jobs at once at most, an hour each.
@app.function(secrets=[r2], cpu=8.0, memory=(2048, 16384), timeout=3600, max_containers=2)
def run(job: dict) -> dict:
    return _run(job)


@app.function(max_containers=2)
@modal.asgi_app(requires_proxy_auth=True)
def api():
    import re

    from fastapi import FastAPI, HTTPException
    from fastapi.responses import JSONResponse

    web = FastAPI()

    @web.post("/jobs")
    def submit(job: dict):
        argv, inputs, dirs = job.get("argv"), job.get("inputs", []), job.get("dirs", [])
        strings = lambda v: isinstance(v, list) and all(isinstance(s, str) and s for s in v)  # noqa: E731
        if not re.fullmatch(r"[a-f0-9]{16,32}", str(job.get("id"))) or not strings(argv) or not argv:
            raise HTTPException(400, "id and argv required")
        if not strings(inputs) or not strings(dirs) or len(inputs) > 500 or len(argv) > 2000:
            raise HTTPException(400, "bad inputs or dirs")
        # The agents run ffmpeg here on their own; anything else only after the user agreed (render.py).
        if not job.get("approved") and argv[0] != "ffmpeg":
            raise HTTPException(403, "only ffmpeg runs without --approved")
        timeout = min(int(job.get("timeout", 3300)), 3300)
        spec = {"id": job["id"], "argv": argv, "inputs": inputs, "dirs": dirs, "timeout": timeout}
        return {"call": run.spawn(spec).object_id}

    @web.get("/jobs/{call_id}")
    def result(call_id: str):
        try:
            return modal.FunctionCall.from_id(call_id).get(timeout=0)
        except TimeoutError:
            return JSONResponse({}, status_code=202)
        except Exception as e:  # the job itself failed (download, upload, crash): render.py renders on n3
            return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)

    @web.delete("/jobs/{call_id}")
    def cancel(call_id: str):
        modal.FunctionCall.from_id(call_id).cancel()
        return {"cancelled": call_id}

    return web
