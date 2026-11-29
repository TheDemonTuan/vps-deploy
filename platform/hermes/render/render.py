#!/usr/bin/env python3
"""render: run a heavy command on this node or on Modal (hermes-render, render/app.py), whichever fits now.

    render [--local | --remote] [--approved] [--timeout SEC] -- COMMAND [ARGS...]

ffmpeg goes to Modal (16 vCPU) when the node is busy, another render of this agent is running, the
video is 4K or would take n3 more than 2 minutes; otherwise it runs here as if called directly. A Modal
or R2 failure renders here instead. Any other command runs only on Modal and only with --approved,
which the agent passes once the user agreed in chat. Every existing file an argument names (also
inside filter strings and ffmpeg concat lists) goes up; every file the command creates or changes
comes back to the same path. Mounted at /usr/local/bin/render in the agents with render_offload.
Environment (the agent's managed .env): RENDER_URL, RENDER_TOKEN (Modal proxy token "id.secret"),
RENDER_R2_ENDPOINT, RENDER_R2_ACCESS_KEY_ID, RENDER_R2_SECRET_ACCESS_KEY (R2 token hermes-render-n3-n4, the video nodes' IPs).
"""
import argparse
import fcntl
import glob
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

BUCKET = "hermes-render"
LOCK = "/tmp/render.lock"
SEP = re.compile(r"""([=:,;'"|\[\]])""")  # filtergraph and option-list separators
# Seconds n3 needs per second of 1080p video with every core free (measured x264 medium: 0.45; edits
# with filters cost more).
N3_SECONDS_PER_1080P_SECOND = 0.6


class RemoteFailed(Exception):
    """Modal or R2 did not do the job: render here instead."""


def say(msg):
    print(f"[render] {msg}", file=sys.stderr, flush=True)


def r2(method, key, *args):
    url = f"{os.environ['RENDER_R2_ENDPOINT']}/{BUCKET}/{urllib.parse.quote(key)}"
    # The key goes through curl's config on stdin, never on a command line.
    config = f'user = "{os.environ["RENDER_R2_ACCESS_KEY_ID"]}:{os.environ["RENDER_R2_SECRET_ACCESS_KEY"]}"\n'
    r = subprocess.run(["curl", "-fsS", "--retry", "3", "-K", "-", "--aws-sigv4", "aws:amz:auto:s3",
                        "-X", method, *args, url], input=config.encode(), capture_output=True)
    if r.returncode:
        raise RemoteFailed(f"R2 {method} {key}: {r.stderr.decode(errors='replace').strip()[-300:]}")


def api(method, path, body=None):
    req = urllib.request.Request(
        os.environ["RENDER_URL"] + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['RENDER_TOKEN']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise RemoteFailed(f"Modal: {e}") from e


class Job:
    """The command rewritten for the job directory, and the files that travel with it."""

    def __init__(self, argv):
        self.uploads = {}  # job path -> local path
        self.outside = {}  # local directory outside the working directory -> its job directory
        self.dirs = set()
        self.extra = []  # rewritten concat lists, deleted afterwards
        self.argv = [argv[0]] + [self.arg(a) for a in argv[1:]]

    def job_path(self, path):
        absolute = os.path.abspath(path)
        rel = os.path.relpath(absolute)
        if rel != ".." and not rel.startswith("../"):
            return rel
        parent = os.path.dirname(absolute)
        return f"{self.outside.setdefault(parent, f'_ext/{len(self.outside)}')}/{os.path.basename(absolute)}"

    def arg(self, arg):
        if arg.startswith("-") or "://" in arg:
            return arg
        if os.path.isfile(arg) or not SEP.search(arg):
            return self.piece(arg)
        return "".join(self.piece(p) if i % 2 == 0 else p for i, p in enumerate(SEP.split(arg)))

    def piece(self, p):
        if not p or p.startswith("-") or not re.search(r"/|\.[A-Za-z][A-Za-z0-9]{0,4}$|%0?\d*d", p):
            return p
        if os.path.isfile(p):
            jp = self.job_path(p)
            self.uploads[jp] = self.concat_list(p, jp) or p
        elif "%" in p:  # image sequence: frames/%04d.png
            for f in glob.glob(re.sub(r"%0?\d*d", "*", p)):
                self.uploads[self.job_path(f)] = f
        elif os.path.exists(p) or not os.path.isdir(os.path.dirname(os.path.abspath(p))):
            return p  # a device (/dev/null) or not a path at all
        jp = self.job_path(p)
        if os.path.dirname(jp):
            self.dirs.add(os.path.dirname(jp))
        return jp

    def concat_list(self, path, jp):
        """A concat demuxer list: its clips go next to it in the job, the list names them there."""
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except (UnicodeDecodeError, OSError):
            return None
        first = next((ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")), "")
        if not (first.startswith("ffconcat") or first.startswith("file ")):
            return None
        out = []
        for ln in lines:
            m = re.match(r"\s*file\s+(.+?)\s*$", ln)
            if m:
                name = m.group(1)
                if name[0] == "'":
                    name = name[1:-1].replace("'\\''", "'")
                clip = os.path.join(os.path.dirname(path), name)
                if os.path.isfile(clip):
                    local = f"_c{len(self.uploads)}_{len(out)}_{os.path.basename(clip)}"
                    self.uploads[os.path.join(os.path.dirname(jp), local)] = clip
                    ln = "file '" + local.replace("'", "'\\''") + "'"
            out.append(ln)
        fd, rewritten = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        self.extra.append(rewritten)
        return rewritten

    def local_path(self, rel):
        """Where a file the job made belongs here; None if it points outside its place."""
        for parent, prefix in self.outside.items():
            if rel.startswith(prefix + "/"):
                base, rest = parent, rel[len(prefix) + 1:]
                break
        else:
            base, rest = os.getcwd(), rel
        dest = os.path.abspath(os.path.join(base, rest))
        return dest if dest.startswith(base.rstrip("/") + "/") else None


def why_remote(argv, job, lock_free):
    """The reason to render on Modal, or None to render here."""
    line = " ".join(argv)
    if re.search(r"(^| )-(c|c:v|vcodec|codec:v) copy\b", line) and not re.search(r" -(vf|filter_complex|lavfi|filter:v) ", line):
        return None  # no re-encode: disk work, fast here
    load = os.getloadavg()[0] / (os.cpu_count() or 1)
    if load >= 0.7:
        return f"node đang bận (tải {load:.0%})"
    if not lock_free:
        return "bot đang có một render khác chạy tại node"
    seconds, pixels = 0.0, 0
    media = [f for f in set(job.uploads.values())
             if not re.search(r"\.(png|jpe?g|webp|bmp|gif|srt|ass|vtt|txt|ttf|otf)$", f, re.I)]
    for path in media[:20]:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                            "-of", "json", path], capture_output=True, timeout=60)
        info = json.loads(r.stdout or b"{}")
        video = [s for s in info.get("streams", []) if s.get("codec_type") == "video" and s.get("width")]
        if video:
            pixels = max(pixels, *(s["width"] * s["height"] for s in video))
            seconds += float(info.get("format", {}).get("duration") or 0)
    if pixels >= 0.9 * 3840 * 2160:
        return "video 4K"
    estimate = seconds * max(pixels, 1280 * 720) / (1920 * 1080) * N3_SECONDS_PER_1080P_SECOND
    if estimate > 120:
        return f"render tại node ước tính ~{estimate / 60:.0f} phút"
    return None


def run_remote(job, approved, timeout):
    jid = secrets.token_hex(8)
    sent = []
    call = None

    def cancel(signum, _frame):
        try:
            if call:
                api("DELETE", f"/jobs/{call}")
        except RemoteFailed:
            pass
        cleanup()
        sys.exit(128 + signum)

    def cleanup():
        for key in sent:
            try:
                r2("DELETE", key)
            except RemoteFailed:
                pass  # the bucket deletes everything after a day anyway

    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    try:
        for jp, local in job.uploads.items():
            sent.append(f"{jid}/in/{jp}")
            r2("PUT", sent[-1], "-T", local)
        status, body = api("POST", "/jobs", {"id": jid, "argv": job.argv, "inputs": list(job.uploads),
                                             "dirs": sorted(job.dirs), "approved": approved, "timeout": timeout})
        if status != 200:
            raise RemoteFailed(f"Modal {status}: {body.get('detail') or body}")
        call = body["call"]
        say(f"đang chạy trên Modal (job {jid}, {len(job.uploads)} file đã gửi)")
        start = time.monotonic()
        while True:
            time.sleep(3)
            status, body = api("GET", f"/jobs/{call}")
            if status == 200:
                break
            if status != 202:
                raise RemoteFailed(f"Modal {status}: {body.get('error') or body}")
            if int(time.monotonic() - start) % 60 < 3:
                say(f"vẫn đang chạy trên Modal ({time.monotonic() - start:.0f} s)")
        for rel in body["outputs"]:
            dest = job.local_path(rel)
            if not dest:
                say(f"bỏ qua {rel}: ngoài thư mục làm việc")
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            sent.append(f"{jid}/out/{rel}")
            r2("GET", sent[-1], "-o", dest + ".render-part")
            os.replace(dest + ".render-part", dest)
        print(body["log"], file=sys.stderr)
        say(f"xong trên Modal: lệnh chạy {body['seconds']} s, mã thoát {body['code']}, {len(body['outputs'])} file về")
        return body["code"]
    finally:
        cleanup()


def main():
    p = argparse.ArgumentParser(prog="render", description=__doc__.split("\n\n")[0])
    where = p.add_mutually_exclusive_group()
    where.add_argument("--local", action="store_true", help="always here (this node)")
    where.add_argument("--remote", action="store_true", help="always on Modal")
    p.add_argument("--approved", action="store_true", help="the user agreed to run this non-ffmpeg command on Modal")
    p.add_argument("--timeout", type=int, default=3300, help="seconds on Modal (max 3300)")
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args()
    argv = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not argv:
        p.error("missing command: render -- ffmpeg ...")
    lock = open(LOCK, "w")
    lock_free = True
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_free = False
    ffmpeg = os.path.basename(argv[0]) == "ffmpeg"
    job, reason = None, None
    if a.local:
        pass
    elif not ffmpeg:
        if not a.approved:
            say("lệnh này không phải ffmpeg: nó chạy trên Modal và tốn credit. Hỏi người dùng trước; "
                "khi họ đồng ý, chạy lại với --approved (hoặc --local để chạy tại node).")
            return 2
        reason = "lệnh được người dùng cho chạy trên Modal"
    elif "-" not in argv[1:] and not any(x.startswith("pipe:") for x in argv[1:]):  # stdin and pipes stay here
        job = Job(argv)
        reason = "chọn --remote" if a.remote else why_remote(argv, job, lock_free)
    if reason:
        job = job or Job(argv)
        say(f"render trên Modal: {reason}")
        try:
            return run_remote(job, a.approved, min(a.timeout, 3300))
        except RemoteFailed as e:
            if not ffmpeg or a.remote:
                say(f"Modal không chạy được: {e}")
                return 1
            say(f"Modal không chạy được ({e}); render tại node")
        finally:
            for f in job.extra:
                os.unlink(f)
    # Here: wait for this agent's other render, then become the command (keeping the lock).
    if not lock_free:
        fcntl.flock(lock, fcntl.LOCK_EX)
    os.set_inheritable(lock.fileno(), True)
    try:
        os.execvp(argv[0], argv)
    except OSError as e:
        say(f"{argv[0]}: {e}")
        return 127


if __name__ == "__main__":
    sys.exit(main())
