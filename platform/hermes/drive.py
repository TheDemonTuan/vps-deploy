#!/usr/bin/env python3
"""drive: this bot's own Google Drive folder (mounted at /usr/local/bin/drive in `drive` agents).

  drive ls [folder]             list a folder (default: the bot's folder)
  drive get <path> [local]      download a file (default: /opt/data/workspace/<its name>)
  drive put <local> [folder]    upload a file; a name that already exists there is refused
  drive mkdir <folder>          create a folder

Paths are relative to the bot's folder. The <agent>-drive sidecar (rclone serve webdav, on the
agent's own network) holds the Google token and serves that folder only; the agent never sees it.
"""
import http.client
import os
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

HOST = os.environ.get("DRIVE_HOST", "")
WORKSPACE = "/opt/data/workspace"
DAV = "{DAV:}"


def die(msg):
    sys.exit(f"drive: {msg}")


def remote(path):
    parts = [p for p in path.strip("/").split("/") if p not in ("", ".")]
    if ".." in parts:
        die("'..' is not allowed: paths stay inside the bot's folder")
    return "/" + "/".join(urllib.parse.quote(p) for p in parts)


def request(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection(HOST, timeout=900, blocksize=1 << 20)
    conn.request(method, path, body=body, headers=headers or {})
    return conn.getresponse()


def exists(path):
    resp = request("PROPFIND", remote(path), headers={"Depth": "0"})
    resp.read()
    return resp.status == 207


def size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def ls(folder=""):
    resp = request("PROPFIND", remote(folder), headers={"Depth": "1"})
    if resp.status != 207:
        die(f"{folder or '/'}: {resp.status} {resp.reason}")
    base = urllib.parse.unquote(remote(folder)).rstrip("/") + "/"
    rows = []
    for r in ET.fromstring(resp.read()).iter(f"{DAV}response"):
        href = urllib.parse.unquote(urllib.parse.urlparse(r.findtext(f"{DAV}href", "")).path)
        name = href.rstrip("/")[len(base):] if href.rstrip("/").startswith(base.rstrip("/")) else href
        name = name.strip("/")
        if not name:
            continue
        prop = r.find(f".//{DAV}prop")
        is_dir = prop.find(f"{DAV}resourcetype/{DAV}collection") is not None
        modified = prop.findtext(f"{DAV}getlastmodified", "")
        length = int(prop.findtext(f"{DAV}getcontentlength", "0") or 0)
        rows.append((not is_dir, name, "folder" if is_dir else size(length), modified))
    for _, name, sz, modified in sorted(rows):
        print(f"{sz:>10}  {modified[5:22]:<17}  {name}{'/' if sz == 'folder' else ''}")
    if not rows:
        print("(empty)")


def get(path, local=None):
    local = os.path.abspath(local or os.path.join(WORKSPACE, os.path.basename(path.rstrip("/"))))
    if os.path.isdir(local):
        local = os.path.join(local, os.path.basename(path.rstrip("/")))
    if os.path.exists(local):
        die(f"{local} already exists: give another local name")
    resp = request("GET", remote(path))
    if resp.status != 200:
        die(f"{path}: {resp.status} {resp.reason}")
    part, start, n = local + ".part", time.time(), 0
    with open(part, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
            n += len(chunk)
    os.replace(part, local)
    print(f"{path} -> {local} ({size(n)}, {size(n / max(time.time() - start, 0.001))}/s)")


def put(local, folder=""):
    if not os.path.isfile(local):
        die(f"{local}: no such file")
    name = f"{folder.strip('/')}/{os.path.basename(local)}".lstrip("/")
    if exists(name):
        die(f"{name} already exists on Drive: rename the local file or pick another folder")
    n, start = os.path.getsize(local), time.time()
    with open(local, "rb") as f:
        resp = request("PUT", remote(name), body=f, headers={"Content-Length": str(n)})
    resp.read()
    if resp.status not in (200, 201, 204):
        die(f"{name}: {resp.status} {resp.reason}")
    print(f"{local} -> Drive {name} ({size(n)}, {size(n / max(time.time() - start, 0.001))}/s)")


def mkdir(folder):
    resp = request("MKCOL", remote(folder))
    resp.read()
    if resp.status == 405:
        die(f"{folder} already exists")
    if resp.status not in (200, 201):
        die(f"{folder}: {resp.status} {resp.reason}")
    print(f"created {folder.strip('/')}/")


def main():
    verbs = {"ls": (ls, 0, 1), "get": (get, 1, 2), "put": (put, 1, 2), "mkdir": (mkdir, 1, 1)}
    args = sys.argv[1:]
    if not args or args[0] not in verbs or not verbs[args[0]][1] <= len(args) - 1 <= verbs[args[0]][2]:
        sys.exit(__doc__)
    if not HOST:
        die("this bot has no Drive folder (DRIVE_HOST is not set)")
    try:
        verbs[args[0]][0](*args[1:])
    except OSError as e:
        die(f"{e} (is {HOST} running?)")


if __name__ == "__main__":
    main()
