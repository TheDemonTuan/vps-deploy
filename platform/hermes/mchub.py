#!/usr/bin/env python3
"""mchub: the owner's packs from MC Hub (thedemontuan.dev), beta included, exactly as the site lists them.

  mchub search <words>                      posts whose title or slug contains the words
  mchub show <slug> [--json]                every release (newest first) and file: label, type, target,
                                            mcVersion, size, languages, beta, media path
  mchub get <slug> [--version V] [--mc V] [--target T]... [--label TEXT] [--all] [--out DIR] [--json]

<slug> may also be a title or slug fragment: one matching post is used (and named), several are listed.
Default: newest release, beta included. Targets: datapack resourcepack addon (bedrock) java mod fabric
forge neoforge quilt modpack shader map. Files go to /opt/data/workspace/mchub/<slug>-<version>/ unless
--out (inside /opt/data/workspace); an existing file is never overwritten. Each file is checked: bytes,
SHA-256 (the media id), ZIP; its contents' kind and pack_format are reported.
Exit 3 = not exactly one match: read the candidates, rerun with a slug/--version/--mc/--target/--label.
Exit 5 = saved, but its contents are not the kind the site says: tell the owner.
Examples:
  "Saitama 3.2.0 beta, Java 26.3, datapack + resource pack"
      mchub get saitama --version 3.2.0 --mc 26.3 --target datapack --target resourcepack
  "newest Saitama for Bedrock"            mchub get saitama --target bedrock
  "what versions does Saitama have?"      mchub show saitama

Reads the site's bot API (mc-hub-api `admin bot-key`) with MCHUB_KEY from the agent's .env, never the
public download pages: no captcha, nothing counted. Mounted at /usr/local/bin/mchub in `mchub` agents.
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
import urllib.parse
import zipfile
import zlib

WORKSPACE = "/opt/data/workspace"
BASE = os.environ.get("MCHUB_URL", "https://thedemontuan.dev")
# Cloudflare refuses Python's default "Python-urllib" agent with 403.
USER_AGENT = "mchub/1"

# mc-hub-api model/validate.go: mediaPathRe (uploaded files), mcVersionRe, mcRangeSepRe.
MEDIA = re.compile(r"^/media/([0-9a-f]{32})/([A-Za-z0-9_][A-Za-z0-9._-]{0,99})$")
MC_VERSION = re.compile(r"^\d{1,3}(?:\.\d{1,3}){1,2}$")
MC_RANGE_SEP = re.compile(r"\s*(?:[-–—]|to)\s*")

LOADERS = {"fabric", "forge", "neoforge", "quilt", "mod"}
JAVA = {"datapack", "resourcepack"} | LOADERS  # the site's split: every target but addon is Java
WORDS = {w: {w} for w in ("datapack", "resourcepack", "addon", "fabric", "forge", "neoforge", "quilt", "mod",
                          "modpack", "shader", "map")}
WORDS.update(dp={"datapack"}, rp={"resourcepack"}, texturepack={"resourcepack"}, bedrock={"addon"},
             mcaddon={"addon"}, mcpack={"addon"}, java=JAVA, javapack=JAVA, javaedition=JAVA, mods=LOADERS)


class NoMatch(Exception):
    """Not exactly one answer; rows are the candidates to choose from."""

    def __init__(self, message, rows=()):
        super().__init__(message)
        self.rows = list(rows)


def parse_mc(v):
    v = v.strip()
    if not MC_VERSION.match(v):
        return None
    parts = [int(p) for p in v.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))  # missing trailing segments count as 0


def mc_in(version, spec):
    """Whether Minecraft `version` is a file's mcVersion: one version, or within a range "A – B"."""
    v = parse_mc(version)
    bounds = [parse_mc(p) for p in MC_RANGE_SEP.split(spec.strip())] if spec and spec.strip() else []
    return v is not None and len(bounds) in (1, 2) and None not in bounds and bounds[0] <= v <= bounds[-1]


def target_of(post, d):
    """A file's platform; files saved before targets existed inherit their post's category."""
    return d.get("target") or post.get("category", "")


def wanted(word):
    """The targets a --target word means ("resource pack", "Java-Pack", "bedrock"...)."""
    key = re.sub(r"[\s_-]+", "", word.lower())
    if key not in WORDS:
        raise ValueError(f"unknown target {word!r}; use one of: {' '.join(sorted(WORDS))}")
    return WORDS[key]


def newest_first(post):
    """The post's releases by date (YYYY-MM-DD), newest first, ties in list order: admins order them by
    hand, so the site picks the newest by date too (mc-hub-api handlers_retention.go)."""
    return sorted(post.get("releases") or [], key=lambda r: r.get("date", ""), reverse=True)


def rows(post, releases=None):
    """One row per file, newest release first: what `show` prints and an ambiguous pick lists."""
    releases = newest_first(post) if releases is None else releases
    return [{"version": r.get("version", ""), "date": r.get("date", ""), "beta": bool(post.get("beta") or r.get("beta")),
             "label": d.get("label", ""), "type": d.get("type", ""), "target": target_of(post, d),
             "mcVersion": d.get("mcVersion", ""), "size": d.get("size", ""), "languages": d.get("languages") or [],
             "url": d.get("url", "")}
            for r in releases for d in r.get("downloads") or []]


def pick(post, version=None, mc=None, targets=(), label=None, everything=False):
    """The release (`version`, else the newest, beta included) and the files the filters select: exactly
    one per requested target, or one in all without targets, unless `everything`. Never a guess."""
    releases = newest_first(post)
    if version:
        # The exact name first, so "3.2.0" still picks one when "v3.2.0" exists too.
        found = [r for r in releases if r.get("version", "").strip() == version.strip()]
        if len(found) != 1:
            want = version.strip().lower().removeprefix("v")
            found = [r for r in releases if r.get("version", "").strip().lower().removeprefix("v") == want]
        if len(found) != 1:
            names = ", ".join(r.get("version", "") for r in (found or releases))
            raise NoMatch(f"{post['slug']} has no release {version!r}; its releases: {names}" if not found else
                          f"{len(found)} releases of {post['slug']} match {version!r} ({names}): give the exact one", rows(post))
        release = found[0]
    elif releases:
        release = releases[0]
    else:
        raise NoMatch(f"{post['slug']} has no releases")
    candidates = rows(post, [release])
    filters = "".join(f" {k} {v!r}" for k, v in (("for Minecraft", mc), ("labelled", label)) if v)
    files = [d for d in release.get("downloads") or []
             if (not mc or mc_in(mc, d.get("mcVersion", ""))) and (not label or label.casefold() in d.get("label", "").casefold())]
    chosen = []
    for word, want in [(w, wanted(w)) for w in targets] or [("", None)]:
        match = [d for d in files if want is None or target_of(post, d) in want]
        if not match or (len(match) > 1 and not everything):
            what = f"{word} files" if word else "files"
            hint = "; narrow it with --target, --mc or --label, or take them all with --all" if match else ""
            raise NoMatch(f"{len(match)} {what} of {post['slug']} {release.get('version', '')}{filters}{hint}", candidates)
        chosen += [d for d in match if d not in chosen]
    external = [d.get("url", "") for d in chosen if not MEDIA.match(d.get("url", ""))]
    if external:
        raise NoMatch("not a file on MC Hub (an external link, not downloaded): " + ", ".join(external), candidates)
    return release, chosen


def die(msg):
    sys.exit(f"mchub: {msg}")


def request(path):
    """GET BASE + path with the bot key. http.client follows no redirect, so the key never leaves BASE."""
    key = os.environ.get("MCHUB_KEY", "")
    if not key:
        die("this bot has no MC Hub key (MCHUB_KEY is not set)")
    url = urllib.parse.urlsplit(BASE)
    connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = connection(url.netloc, timeout=120)
    conn.request("GET", url.path.rstrip("/") + path, headers={"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT})
    return conn.getresponse()


def api(path):
    """The JSON the bot API answers at path; None for 404 (no such post)."""
    resp = request(path)
    body = resp.read()
    if resp.status == 404:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        die(f"{path}: HTTP {resp.status}, not JSON")
    if resp.status != 200:
        code = data.get("error", {}).get("code", "") if isinstance(data, dict) else ""
        die(f"{path}: HTTP {resp.status} {code}".rstrip())
    return data


POST_COLS = ("slug", "title", "locale", "category", "version", "hasBeta")
FILE_COLS = ("version", "date", "beta", "label", "type", "target", "mcVersion", "size", "languages", "url")


def resolve(name):
    """The published post `name` (slug or alias), else the one post whose title or slug contains it."""
    post = api("/api/bot/posts/" + urllib.parse.quote(name.strip().lower(), safe=""))
    if post is not None:
        return post
    found = api("/api/bot/posts?limit=50&q=" + urllib.parse.quote(name.strip(), safe=""))
    if found is None:
        die("the site has no bot API (an mc-hub-api without `admin bot-key`)")
    hits = found.get("items") or []
    if len(hits) != 1:
        raise NoMatch(f"{len(hits)} published posts match {name!r}" + ("; rerun with one slug" if hits else ""),
                      [{c: h.get(c) for c in POST_COLS} for h in hits])
    print(f"mchub: {name!r} is the post {hits[0]['slug']} ({hits[0].get('title', '')})", file=sys.stderr)
    return api("/api/bot/posts/" + urllib.parse.quote(hits[0]["slug"], safe="")) or die(f"{hits[0]['slug']} is gone")


def download(path, out_dir):
    """Save the MC Hub file at `path` into out_dir: byte count and SHA-256 checked, nothing overwritten."""
    m = MEDIA.match(path)
    if not m:
        die(f"{path!r} is not an MC Hub file path")
    file_id, name = m.groups()
    out, root = os.path.realpath(out_dir), os.path.realpath(WORKSPACE)
    if os.path.commonpath([out, root]) != root:
        die(f"{out_dir} is outside {WORKSPACE}")
    os.makedirs(out, exist_ok=True)
    dest = os.path.join(out, name)
    if os.path.lexists(dest):
        die(f"{dest} already exists: pick another --out")
    resp = request(path)
    if resp.status != 200:
        die(f"{path}: HTTP {resp.status}")
    length = resp.getheader("Content-Length")
    digest, n = hashlib.sha256(), 0
    tmp = tempfile.NamedTemporaryFile(dir=out, prefix=f".{name}.", suffix=".part", delete=False)
    try:
        with tmp:
            while chunk := resp.read(1 << 20):
                tmp.write(chunk)
                digest.update(chunk)
                n += len(chunk)
        sha = digest.hexdigest()
        if length is not None and length.strip() != str(n):
            die(f"{name}: received {n} bytes, the site's file has {length}")
        # The media id is the first 128 bits of the file's SHA-256 (mc-hub-api media.Ingest).
        if sha[:32] != file_id:
            die(f"{name}: SHA-256 {sha} does not match the file's id {file_id}")
        os.chmod(tmp.name, 0o644)
        os.link(tmp.name, dest)  # refuses a dest that appeared meanwhile: never overwrite
    finally:
        os.unlink(tmp.name)
    return {"path": dest, "bytes": n, "sha256": sha, "size_checked": length is not None, **pack_info(dest)}


ZIP_NAMES = (".zip", ".mcpack", ".mcaddon", ".mcworld", ".jar", ".mrpack")
LOADER_FILES = (("fabric.mod.json", "fabric"), ("quilt.mod.json", "quilt"),
                ("META-INF/neoforge.mods.toml", "neoforge"), ("META-INF/mods.toml", "forge"))


def pack_info(file):
    """What a file holds, from its ZIP entries only (nothing is extracted): kind and pack.mcmeta formats."""
    if not zipfile.is_zipfile(file):
        named_zip = file.lower().endswith(ZIP_NAMES)  # a ZIP by name that is none is damaged
        return {"zip": named_zip, "zip_ok": False if named_zip else None, "kind": None, "pack": {}}
    try:
        with zipfile.ZipFile(file) as z:
            # shortcut: testzip inflates every entry (CPU, no disk); fine for the owner's own uploads of
            # at most 95 MiB, revisit if mchub ever reads files from elsewhere.
            ok = z.testzip() is None
            names = z.namelist()
            top = {n.split("/", 1)[0] for n in names if "/" in n}
            pack = {}
            if "pack.mcmeta" in names:
                try:
                    meta = json.loads(z.read("pack.mcmeta").decode("utf-8-sig")).get("pack", {})
                    pack = {k: meta[k] for k in ("pack_format", "min_format", "max_format", "supported_formats") if k in meta}
                except (ValueError, AttributeError, TypeError):
                    pass
                kind = "+".join(k for k, d in (("datapack", "data"), ("resourcepack", "assets")) if d in top) or "unknown"
            elif any(n.count("/") <= 1 and n.rsplit("/", 1)[-1] == "manifest.json" for n in names) \
                    or any(n.endswith((".mcpack", ".mcaddon")) for n in names):
                kind = "bedrock"
            else:
                kind = next((k for f, k in LOADER_FILES if f in names), "unknown")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError):
        return {"zip": True, "zip_ok": False, "kind": "unknown", "pack": {}}
    return {"zip": True, "zip_ok": ok, "kind": kind, "pack": pack}


def kind_matches(target, kind):
    """Whether a file's contents fit the target the site gives it; contents that cannot be read (not a
    ZIP) or targets without a checkable layout (modpack, shader, map) are not judged."""
    if kind is None:
        return True
    if target in ("datapack", "resourcepack"):
        return target in kind.split("+")
    if target == "addon":
        return kind == "bedrock"
    if target == "mod":
        return kind in LOADERS
    if target in LOADERS:
        return kind == target
    return True


def text(v):
    if isinstance(v, list):
        return ",".join(map(str, v))
    if v is True:
        return "yes"
    return "" if v is None or v is False else str(v)


def table(items, cols):
    cells = [list(cols)] + [[text(it.get(c)) for c in cols] for it in items]
    widths = [max(len(row[i]) for row in cells) for i in range(len(cols))]
    for row in cells:
        print("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())


def show_rows(items, as_json):
    if as_json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
    elif items:
        table(items, FILE_COLS if "url" in items[0] else POST_COLS)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mchub", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    search = sub.add_parser("search", help="posts whose title or slug contains the words")
    search.add_argument("words", nargs="+")
    show = sub.add_parser("show", help="every release and file of a post")
    show.add_argument("name")
    get = sub.add_parser("get", help="download the files the filters select, verified")
    get.add_argument("name")
    get.add_argument("--version", help="release version (default: the newest, beta included)")
    get.add_argument("--mc", help="Minecraft version the file must support, e.g. 26.3")
    get.add_argument("--target", action="append", default=[], help="file kind, repeatable: datapack, resourcepack, bedrock, java, mod...")
    get.add_argument("--label", help="text the file's label must contain")
    get.add_argument("--all", action="store_true", help="take every file that matches, not exactly one per target")
    get.add_argument("--out", help=f"directory inside {WORKSPACE} (default: {WORKSPACE}/mchub/<slug>-<version>)")
    for p in (search, show, get):
        p.add_argument("--json", action="store_true", help="print JSON")
    a = ap.parse_args(argv)
    for word in getattr(a, "target", []):
        try:
            wanted(word)
        except ValueError as e:
            ap.error(str(e))
    try:
        if a.cmd == "search":
            found = api("/api/bot/posts?limit=50&q=" + urllib.parse.quote(" ".join(a.words), safe=""))
            if found is None:
                die("the site has no bot API (an mc-hub-api without `admin bot-key`)")
            items = [{c: h.get(c) for c in POST_COLS} for h in found.get("items") or []]
            show_rows(items, a.json)
            return 0 if items else 3
        post = resolve(a.name)
        if a.cmd == "show":
            if a.json:
                print(json.dumps({"slug": post.get("slug"), "title": post.get("title"), "category": post.get("category"),
                                  "locale": post.get("locale", ""), "beta": bool(post.get("beta")), "files": rows(post)},
                                 ensure_ascii=False, indent=1))
            else:
                # A translation's releases can lag its en original (mc-hub-api retention.go), so name the locale.
                print(f"{post.get('slug')}: {post.get('title')} ({post.get('category')}, {post.get('locale', '')})")
                table(rows(post), FILE_COLS)
            return 0
        release, files = pick(post, a.version, a.mc, a.target, a.label, a.all)
        version = release.get("version", "")
        out = a.out or os.path.join(WORKSPACE, "mchub", f"{post['slug']}-{re.sub(r'[^A-Za-z0-9._-]', '-', version) or 'release'}")
        beta = bool(post.get("beta") or release.get("beta"))
        reports = []
        for d in files:
            report = download(d["url"], out)
            report.update(label=d.get("label", ""), target=target_of(post, d), mcVersion=d.get("mcVersion", ""),
                          languages=d.get("languages") or [], version=version, beta=beta, locale=post.get("locale", ""))
            reports.append(report)
    except NoMatch as e:
        print(f"mchub: {e}", file=sys.stderr)
        show_rows(e.rows, a.json)
        return 3
    except (OSError, http.client.HTTPException) as e:
        die(f"{type(e).__name__}: {e}")
    if a.json:
        print(json.dumps(reports, ensure_ascii=False, indent=1))
    for r in reports:
        if not a.json:
            pack = " ".join(f"{k} {text(v)}" for k, v in r["pack"].items())
            print(f"saved {r['path']}  {r['bytes']} bytes  sha256 ok  size {'ok' if r['size_checked'] else 'not sent, sha256 only'}"
                  f"  zip {'ok' if r['zip_ok'] else 'n/a' if not r['zip'] else 'DAMAGED'}  contents {r['kind'] or 'n/a'} {pack}".rstrip()
                  + f"  (site: {r['target']}, MC {r['mcVersion'] or '?'}, {r['label']}, {version}{' beta' if beta else ''}, {r['locale']})")
    damaged = [r for r in reports if r["zip"] and not r["zip_ok"]]
    odd = [r for r in reports if not kind_matches(r["target"], r["kind"])]
    for r in damaged:
        print(f"mchub: ERROR {r['path']}: the ZIP is damaged (the site's own file is)", file=sys.stderr)
    for r in odd:
        print(f"mchub: WARNING {r['path']}: the site says {r['target']}, its contents are {r['kind']}", file=sys.stderr)
    return 1 if damaged else 5 if odd else 0


if __name__ == "__main__":
    sys.exit(main())
