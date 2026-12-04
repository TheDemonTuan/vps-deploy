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
import re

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


def rows(post, releases=None):
    """One row per file, newest release first: what `show` prints and an ambiguous pick lists."""
    releases = (post.get("releases") or []) if releases is None else releases
    return [{"version": r.get("version", ""), "date": r.get("date", ""), "beta": bool(post.get("beta") or r.get("beta")),
             "label": d.get("label", ""), "type": d.get("type", ""), "target": target_of(post, d),
             "mcVersion": d.get("mcVersion", ""), "size": d.get("size", ""), "languages": d.get("languages") or [],
             "url": d.get("url", "")}
            for r in releases for d in r.get("downloads") or []]


def pick(post, version=None, mc=None, targets=(), label=None, everything=False):
    """The release (`version`, else the newest, beta included) and the files the filters select: exactly
    one per requested target, or one in all without targets, unless `everything`. Never a guess."""
    releases = post.get("releases") or []
    if version:
        want = version.strip().lower().removeprefix("v")
        found = [r for r in releases if r.get("version", "").strip().lower().removeprefix("v") == want]
        if not found:
            raise NoMatch(f"{post['slug']} has no release {version!r}; its releases: "
                          + ", ".join(r.get("version", "") for r in releases), rows(post))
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
