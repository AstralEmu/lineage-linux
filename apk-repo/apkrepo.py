#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Rolling resolution and APKINDEX rendering for the Astraloid apk repository.

Two commands are run by apk-repo/build.sh:

  resolve <recipes-dir> <srcdest>
      Read the upstream metadata of every recipe (latest FEX release tag and its
      gitlink submodules, the SteamRT4 arm64 SDK sysroot from Valve's
      latest-public-stable directory, the Steam Linux Runtime 4 arm64 tarball
      and the latest Valve steam-launcher version), download each source into
      srcdest, verify the SHA-256 that upstream publishes where one exists,
      and rewrite the "resolved" block of each APKBUILD in place (pkgver,
      source, sha512sums and the FEX helper variables). No version or hash is
      committed in the APKBUILDs: the repository rolls at build time.

  index <apk-dir> <privkey> <pubkey>
      Parse every .apk of the directory (all of them must carry a signature
      member), render the APKINDEX control file and sign it with abuild-sign.
      The renderer is pure Python so its output is testable offline.

Every network access goes through a Fetcher object, so the unit tests replace
it with fixtures and never touch the network.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

GITHUB_API = "https://api.github.com"
FEX_REPO = "FEX-Emu/FEX"
STEAMRT_BASE = "https://repo.steampowered.com/steamrt4/images/latest-public-stable"
STEAM_LISTING = "https://repo.steampowered.com/steam/archive/stable/"
SDK_TARBALL = "com.valvesoftware.SteamRuntime.Sdk-arm64-steamrt4-sysroot.tar.gz"
SLR_TARBALL = "SteamLinuxRuntime_4-arm64.tar.xz"
MARK_BEGIN = "# >>> resolved"
MARK_END = "# <<< resolved"
FEX_TAG = re.compile(r"FEX-(\d+(?:\.\d+)+)")
STEAMRT_VERSION = re.compile(r"\d+\.\d+\.\d{8}\.\d+")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
COMMIT_HEX = re.compile(r"[0-9a-f]{40}")
LAUNCHER_TARBALL = re.compile(r"steam_(\d+(?:\.\d+)+)\.tar\.gz")
MESA_GIT = "https://gitlab.freedesktop.org/mesa/mesa.git"
MESA_BRANCH = "main"
MESA_VERSION_FILE = re.compile(r"(\d+\.\d+\.\d+)(?:-[A-Za-z0-9.]+)?")
BANNERS_RAW = "https://raw.githubusercontent.com/The412Banner/Banners-Turnip/HEAD/"
BANNERS_LIST = "banners-patches.list"
BANNERS_PATH = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*\.(?:patch|py)"
)


class ResolveError(Exception):
    """An upstream answer, a source or a package is not what the recipe expects."""


def _text(data):
    return data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else data


def decode_body(body, encoding):
    """Undo a Content-Encoding the server or a CDN may apply."""
    if not encoding or encoding.lower() == "identity":
        return body
    if encoding.lower() == "gzip":
        return gzip.decompress(body)
    raise ResolveError(f"unsupported Content-Encoding: {encoding!r}")


def https_opener():
    """An opener that can only speak HTTPS.

    urllib's default opener also reads file:, ftp: and plain http: URLs, and
    follows a redirect to them. Every upstream is HTTPS, so no other protocol
    handler is installed and such a URL or redirect is refused.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler,
        urllib.request.UnknownHandler,
        urllib.request.HTTPSHandler,
        urllib.request.HTTPDefaultErrorHandler,
        urllib.request.HTTPRedirectHandler,
        urllib.request.HTTPErrorProcessor,
    ):
        opener.add_handler(handler())
    return opener


class UrllibFetcher:
    """The real Fetcher: HTTPS through urllib, GitHub API token optional."""

    def __init__(self, token=None, opener=None):
        self.token = token
        self.opener = opener or https_opener()

    def get(self, url):
        request = urllib.request.Request(
            url, headers={"User-Agent": "astraloid-apk-repo"}
        )
        if self.token and url.startswith(GITHUB_API):
            request.add_header("Authorization", "Bearer " + self.token)
        with self.opener.open(request, timeout=120) as response:
            return decode_body(
                response.read(), response.headers.get("Content-Encoding")
            )

    def download(self, url, dest):
        part = Path(str(dest) + ".part")
        sha512 = hashlib.sha512()
        sha256 = hashlib.sha256()
        request = urllib.request.Request(
            url, headers={"User-Agent": "astraloid-apk-repo"}
        )
        try:
            with (
                self.opener.open(request, timeout=300) as response,
                open(part, "wb") as out,
            ):
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    sha512.update(chunk)
                    sha256.update(chunk)
                    out.write(chunk)
            os.replace(part, dest)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        return sha512.hexdigest(), sha256.hexdigest()


def _hash_file(path):
    sha512 = hashlib.sha512()
    sha256 = hashlib.sha256()
    with open(path, "rb") as source:
        while True:
            chunk = source.read(1 << 20)
            if not chunk:
                break
            sha512.update(chunk)
            sha256.update(chunk)
    return sha512.hexdigest(), sha256.hexdigest()


def ensure_source(fetcher, srcdest, url, alias, sha256=None):
    """Make srcdest/alias the content of url and return its SHA-512.

    When upstream publishes the SHA-256 (Valve's SHA256SUMS), a mismatch is
    fatal: the file is removed and nothing is built from it.
    """
    if not alias or "/" in alias:
        raise ResolveError(f"invalid source alias: {alias!r}")
    dest = Path(srcdest) / alias
    if dest.is_file():
        sha512, got256 = _hash_file(dest)
        if sha256 is None or got256 == sha256:
            return sha512
        # The alias is stable across upstream updates (SteamRT tarballs), so a
        # cached copy with another hash is an older version, not a failure:
        # replace it with the bytes the current SHA256SUMS vouches for.
        dest.unlink(missing_ok=True)
    sha512, got256 = fetcher.download(url, dest)
    if sha256 is not None and got256 != sha256:
        dest.unlink(missing_ok=True)
        raise ResolveError(
            f"SHA-256 mismatch for {alias}: expected {sha256}, got {got256}"
        )
    return sha512


def parse_fex_tag(tag):
    match = FEX_TAG.fullmatch(tag or "")
    if not match:
        raise ResolveError(f"unexpected FEX release tag: {tag!r}")
    return match.group(1)


def parse_steamrt_version(text):
    lines = [line.strip() for line in _text(text).splitlines() if line.strip()]
    if not lines or not STEAMRT_VERSION.fullmatch(lines[0]):
        raise ResolveError(f"unexpected SteamRT version: {lines[:1]!r}")
    return lines[0]


def parse_sha256sums(text):
    sums = {}
    for line in _text(text).splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or not SHA256_HEX.fullmatch(parts[0]):
            raise ResolveError(f"malformed SHA256SUMS line: {line!r}")
        sums[parts[1].lstrip("*")] = parts[0]
    return sums


def parse_gitmodules(text):
    """Return {path: repository URL} from a .gitmodules file."""
    modules = {}
    current = {}

    def flush():
        if "path" in current and "url" in current:
            modules[current["path"]] = current["url"]
        current.clear()

    for raw in _text(text).splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[submodule"):
            flush()
            continue
        if "=" not in line:
            raise ResolveError(f"malformed .gitmodules line: {raw!r}")
        key, value = (part.strip() for part in line.split("=", 1))
        if key in ("path", "url"):
            current[key] = value
    flush()
    return modules


def parse_gitlinks(tree):
    """Return the sorted (path, sha) of the gitlink entries of a GitHub tree."""
    if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
        raise ResolveError("GitHub tree response has no tree list")
    if tree.get("truncated"):
        raise ResolveError("GitHub tree listing is truncated")
    links = []
    for entry in tree["tree"]:
        if entry.get("mode") == "160000":
            path = entry.get("path")
            sha = entry.get("sha")
            if not isinstance(path, str) or not COMMIT_HEX.fullmatch(sha or ""):
                raise ResolveError(f"malformed gitlink entry: {entry!r}")
            links.append((path, sha))
    return sorted(links)


def submodule_sources(tree, modules):
    """Build one source per FEX submodule from the tag tree and .gitmodules."""
    sources = []
    for path, sha in parse_gitlinks(tree):
        base = modules.get(path)
        if not base:
            raise ResolveError(f"submodule {path} is missing from .gitmodules")
        base = base.rstrip("/")
        base = base.removesuffix(".git")
        if not base.startswith("https://"):
            raise ResolveError(f"submodule {path} has a non-HTTPS URL: {base!r}")
        repo = base.rsplit("/", 1)[-1]
        alias = "sub-" + path.replace("/", "__") + "-" + sha + ".tar.gz"
        sources.append(
            {
                "path": path,
                "sha": sha,
                "alias": alias,
                "repo_dir": f"{repo}-{sha}",
                "url": f"{base}/archive/{sha}.tar.gz",
                "sha256": None,
            }
        )
    return sources


def github_tag_commit(fetcher, repo, tag):
    """Resolve an (annotated or lightweight) GitHub tag to its commit SHA."""
    url = "{}/repos/{}/git/ref/tags/{}".format(
        GITHUB_API,
        repo,
        urllib.parse.quote(tag, safe=""),
    )
    obj = json.loads(_text(fetcher.get(url))).get("object") or {}
    for _ in range(5):
        if obj.get("type") == "commit":
            sha = obj.get("sha", "")
            if not COMMIT_HEX.fullmatch(sha):
                raise ResolveError(f"malformed commit SHA for tag {tag}")
            return sha
        if obj.get("type") == "tag":
            url = "{}/repos/{}/git/tags/{}".format(GITHUB_API, repo, obj.get("sha"))
            obj = json.loads(_text(fetcher.get(url))).get("object") or {}
            continue
        raise ResolveError(
            "unexpected object type for tag {}: {!r}".format(tag, obj.get("type"))
        )
    raise ResolveError(f"tag {tag} points to a chain deeper than five tags")


def steam_launcher_version(listing):
    versions = LAUNCHER_TARBALL.findall(_text(listing))
    if not versions:
        raise ResolveError("no steam launcher tarball in the Steam listing")
    return max(
        versions, key=lambda version: tuple(int(part) for part in version.split("."))
    )


def _quote(value):
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return '"' + escaped + '"'


def render_block(pairs):
    """Render APKBUILD variable assignments that a POSIX shell reads back."""
    lines = []
    for key, value in pairs:
        if re.fullmatch(r"[A-Za-z0-9._+-]*", value):
            lines.append(key + "=" + value)
        else:
            lines.append(key + "=" + _quote(value))
    return "\n".join(lines)


def rewrite_apkbuild(text, block):
    """Replace the lines between the resolved markers with block."""
    if text.count(MARK_BEGIN) != 1 or text.count(MARK_END) != 1:
        raise ResolveError("APKBUILD must carry exactly one resolved marker pair")
    begin = text.index(MARK_BEGIN) + len(MARK_BEGIN)
    end = text.index(MARK_END)
    if end < begin:
        raise ResolveError("resolved markers are out of order")
    return text[:begin] + "\n" + block.rstrip("\n") + "\n" + text[end:]


def apply_apkbuild(path, block):
    path = Path(path)
    path.write_text(rewrite_apkbuild(path.read_text(), block), encoding="utf-8")


def resolve_fex(fetcher, srcdest):
    release = json.loads(
        _text(fetcher.get(f"{GITHUB_API}/repos/{FEX_REPO}/releases/latest"))
    )
    tag = release.get("tag_name")
    pkgver = parse_fex_tag(tag)
    commit = github_tag_commit(fetcher, FEX_REPO, tag)
    tree = json.loads(
        _text(fetcher.get(f"{GITHUB_API}/repos/{FEX_REPO}/git/trees/{tag}?recursive=1"))
    )
    modules = parse_gitmodules(
        _text(
            fetcher.get(
                f"https://raw.githubusercontent.com/{FEX_REPO}/{tag}/.gitmodules"
            )
        )
    )
    sources = [
        {
            "alias": f"FEX-{pkgver}.tar.gz",
            "url": f"https://github.com/{FEX_REPO}/archive/refs/tags/{tag}.tar.gz",
            "sha256": None,
        }
    ]
    submodules = submodule_sources(tree, modules)
    sources.extend(
        {"alias": s["alias"], "url": s["url"], "sha256": None} for s in submodules
    )
    sdkver = parse_steamrt_version(_text(fetcher.get(STEAMRT_BASE + "/VERSION.txt")))
    sums = parse_sha256sums(_text(fetcher.get(STEAMRT_BASE + "/SHA256SUMS")))
    if SDK_TARBALL not in sums:
        raise ResolveError(f"{SDK_TARBALL} is missing from the SteamRT SHA256SUMS")
    sources.append(
        {
            "alias": "steamrt4-sdk-sysroot.tar.gz",
            "url": f"{STEAMRT_BASE}/{SDK_TARBALL}",
            "sha256": sums[SDK_TARBALL],
        }
    )
    sha512 = {}
    for source in sources:
        sha512[source["alias"]] = ensure_source(
            fetcher, srcdest, source["url"], source["alias"], source["sha256"]
        )
    lines = ["{}::{}".format(s["alias"], s["url"]) for s in sources]
    sums = ["{}  {}".format(sha512[s["alias"]], s["alias"]) for s in sources]
    block = render_block(
        [
            ("pkgver", pkgver),
            ("_fecommit", commit),
            ("_sdkver", sdkver),
            ("source", "\n".join(lines)),
            ("sha512sums", "\n".join(sums)),
        ]
    )
    submap = "".join(
        "{} {} {}\n".format(s["path"], s["repo_dir"], s["alias"]) for s in submodules
    )
    return {"pkgver": pkgver, "block": block, "submap": submap}


def resolve_steam_runtime(fetcher, srcdest):
    pkgver = parse_steamrt_version(_text(fetcher.get(STEAMRT_BASE + "/VERSION.txt")))
    sums = parse_sha256sums(_text(fetcher.get(STEAMRT_BASE + "/SHA256SUMS")))
    if SLR_TARBALL not in sums:
        raise ResolveError(f"{SLR_TARBALL} is missing from the SteamRT SHA256SUMS")
    url = f"{STEAMRT_BASE}/{SLR_TARBALL}"
    sha512 = ensure_source(fetcher, srcdest, url, SLR_TARBALL, sums[SLR_TARBALL])
    block = render_block(
        [
            ("pkgver", pkgver),
            ("source", f"{SLR_TARBALL}::{url}"),
            ("sha512sums", f"{sha512}  {SLR_TARBALL}"),
        ]
    )
    return {"pkgver": pkgver, "block": block}


def resolve_steam(fetcher, srcdest):
    del srcdest
    pkgver = steam_launcher_version(_text(fetcher.get(STEAM_LISTING)))
    return {"pkgver": pkgver, "block": render_block([("pkgver", pkgver)])}


def run_git(args, cwd=None):
    """Run git and return its standard output (bytes); a failure raises."""
    try:
        done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", b"") or b""
        raise ResolveError(
            "git {} failed: {}".format(
                " ".join(args[:2]), detail.decode("utf-8", "replace").strip() or error
            )
        ) from error
    return done.stdout


def mesa_snapshot(git, srcdest):
    """Fetch the tip of Mesa main and make srcdest/mesa-<pkgver>.tar.gz of it.

    pkgver is the base version of the VERSION file plus _git and the UTC
    commit time to the minute, so a later commit always sorts after an earlier
    one. The gitlab releases API answers 403 to non-browser clients, so the
    resolver asks the git server itself (one commit, no history).
    """
    with tempfile.TemporaryDirectory(dir=srcdest) as tmp:
        git(["init", "-q", tmp])
        git(
            ["fetch", "-q", "--depth=1", MESA_GIT, "refs/heads/" + MESA_BRANCH], cwd=tmp
        )
        commit = git(["rev-parse", "FETCH_HEAD"], cwd=tmp).decode("utf-8").strip()
        if not COMMIT_HEX.fullmatch(commit):
            raise ResolveError(
                f"Mesa {MESA_BRANCH} did not resolve to a commit: {commit!r}"
            )
        stamp = (
            git(["log", "-1", "--format=%ct", commit], cwd=tmp).decode("utf-8").strip()
        )
        if not stamp.isdigit():
            raise ResolveError(f"no commit time for Mesa {commit}")
        version = git(["show", commit + ":VERSION"], cwd=tmp).decode("utf-8").strip()
        match = MESA_VERSION_FILE.fullmatch(version)
        if not match:
            raise ResolveError(f"unexpected Mesa VERSION file: {version!r}")
        pkgver = "{}_git{}".format(
            match.group(1), time.strftime("%Y%m%d%H%M", time.gmtime(int(stamp)))
        )
        alias = f"mesa-{pkgver}.tar.gz"
        part = Path(srcdest) / (alias + ".part")
        git(
            [
                "archive",
                "--format=tar.gz",
                f"--prefix=mesa-{pkgver}/",
                "-o",
                str(part),
                commit,
            ],
            cwd=tmp,
        )
        os.replace(part, Path(srcdest) / alias)
    return {"commit": commit, "pkgver": pkgver, "alias": alias}


def parse_patch_list(text):
    """The reviewed allow list of Banners-Turnip files: "<sha256>  <path>" lines.

    Returns (sha256, path, alias) tuples. The path stays inside the upstream
    repository and names a .patch or a .py file; nothing else is fetched.
    """
    entries = []
    seen = set()
    for raw in _text(text).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 2 or not SHA256_HEX.fullmatch(fields[0]):
            raise ResolveError(f"malformed patch list line: {raw!r}")
        digest, path = fields
        if not BANNERS_PATH.fullmatch(path) or ".." in path.split("/"):
            raise ResolveError(f"unacceptable patch path: {path!r}")
        if path in seen:
            raise ResolveError(f"patch listed twice: {path}")
        seen.add(path)
        entries.append((digest, path, "banners-" + path.replace("/", "-")))
    return entries


def resolve_turnip(fetcher, srcdest, patch_list, git=run_git):
    """The source of turnip-kgsl (L55): Mesa main and the reviewed Banners-Turnip patches.

    A patch file whose SHA-256 is not the reviewed one is never used: it is
    removed, named on stderr and left out of the package, and the build goes on
    with the others (the upstream author may have changed it; it needs a new
    review before its hash is entered in the list).
    """
    Path(srcdest).mkdir(parents=True, exist_ok=True)
    snapshot = mesa_snapshot(git, srcdest)
    sha512, _ = _hash_file(Path(srcdest) / snapshot["alias"])
    accepted = []
    for digest, path, alias in parse_patch_list(
        Path(patch_list).read_text(encoding="utf-8")
    ):
        url = BANNERS_RAW + path
        try:
            patch_sha512 = ensure_source(fetcher, srcdest, url, alias, digest)
        except (ResolveError, OSError) as error:
            print(f"warning: {path} left out of turnip-kgsl: {error}", file=sys.stderr)
            (Path(srcdest) / alias).unlink(missing_ok=True)
            continue
        accepted.append((alias, url, patch_sha512))
    block = render_block(
        [
            ("pkgver", snapshot["pkgver"]),
            ("_mesa_commit", snapshot["commit"]),
            (
                "_mesa_url",
                "https://gitlab.freedesktop.org/mesa/mesa/-/archive/{0}/mesa-{0}.tar.gz".format(
                    snapshot["commit"]
                ),
            ),
            ("_mesa_sha512", sha512),
            ("_banner_patches", " ".join(alias for alias, _, _ in accepted)),
            (
                "_banner_source",
                "\n".join(f"{alias}::{url}" for alias, url, _ in accepted),
            ),
            (
                "_banner_sums",
                "\n".join(f"{digest}  {alias}" for alias, _, digest in accepted),
            ),
        ]
    )
    return {"pkgver": snapshot["pkgver"], "block": block}


def resolve_all(recipes, srcdest, fetcher, git=run_git):
    recipes = Path(recipes)
    Path(srcdest).mkdir(parents=True, exist_ok=True)
    versions = {}
    fex = resolve_fex(fetcher, srcdest)
    apply_apkbuild(recipes / "fex-emu" / "APKBUILD", fex["block"])
    (recipes / "fex-emu" / "submodules.map").write_text(fex["submap"], encoding="utf-8")
    versions["fex-emu"] = fex["pkgver"]
    runtime = resolve_steam_runtime(fetcher, srcdest)
    apply_apkbuild(recipes / "steam-runtime-arm64" / "APKBUILD", runtime["block"])
    versions["steam-runtime-arm64"] = runtime["pkgver"]
    steam = resolve_steam(fetcher, srcdest)
    apply_apkbuild(recipes / "steam" / "APKBUILD", steam["block"])
    versions["steam"] = steam["pkgver"]
    turnip = resolve_turnip(
        fetcher, srcdest, recipes / "turnip-kgsl" / BANNERS_LIST, git
    )
    apply_apkbuild(recipes / "turnip-kgsl" / "APKBUILD", turnip["block"])
    versions["turnip-kgsl"] = turnip["pkgver"]
    return versions


def _gzip_members(data):
    """Split a concatenated gzip stream into (compressed, uncompressed) pairs."""
    members = []
    pos = 0
    total = len(data)
    while pos < total:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decomp.decompress(data[pos:])
        if not decomp.eof:
            raise ResolveError("truncated gzip member in apk")
        consumed = (total - pos) - len(decomp.unused_data)
        members.append((data[pos : pos + consumed], raw))
        pos += consumed
    return members


def _tar_names(raw):
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            return archive.getnames()
    except tarfile.TarError as error:
        raise ResolveError(f"member is not a tar archive: {error}") from error


def _read_pkginfo(raw, path):
    info = {}
    lists = ("depend", "provides", "replaces", "install_if")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        names = archive.getnames()
        member = "./.PKGINFO" if "./.PKGINFO" in names else ".PKGINFO"
        if member not in names:
            raise ResolveError(f"{path}: control member has no .PKGINFO")
        payload = archive.extractfile(member).read().decode("utf-8")
    for line in payload.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key in lists:
            info.setdefault(key, []).append(value)
        else:
            info[key] = value
    return info


def parse_apk(path):
    """Read one signed apk and return its APKINDEX fields."""
    path = Path(path)
    data = path.read_bytes()
    members = _gzip_members(data)
    if not members:
        raise ResolveError(f"{path.name}: empty apk")
    if not any(name.startswith(".SIGN.") for name in _tar_names(members[0][1])):
        raise ResolveError(f"{path.name}: unsigned apk")
    if len(members) != 3:
        raise ResolveError(
            f"{path.name}: expected signature, control and data members, got {len(members)}"
        )
    control_compressed, control_raw = members[1]
    info = _read_pkginfo(control_raw, path.name)
    for field in ("pkgname", "pkgver", "arch", "size", "pkgdesc", "url", "license"):
        if not info.get(field):
            raise ResolveError(f"{path.name}: .PKGINFO has no {field}")
    record = {
        "C": "Q1"
        # The "Q1" checksum of the APKINDEX format is SHA-1 by definition;
        # authenticity comes from the signatures, not from this value.
        + base64.b64encode(
            hashlib.sha1(control_compressed, usedforsecurity=False).digest()
        ).decode("ascii"),
        "P": info["pkgname"],
        "V": info["pkgver"],
        "A": info["arch"],
        "S": str(len(data)),
        "I": info["size"],
        "T": info["pkgdesc"],
        "U": info["url"],
        "L": info["license"],
        "o": info.get("origin", info["pkgname"]),
        "m": info.get("maintainer") or info.get("packager", ""),
        "t": info.get("builddate", ""),
    }
    if info.get("commit"):
        record["c"] = info["commit"]
    for key, fields in (
        ("D", "depend"),
        ("p", "provides"),
        ("r", "replaces"),
        ("i", "install_if"),
    ):
        if info.get(fields):
            record[key] = " ".join(info[fields])
    return record


INDEX_ORDER = (
    "C",
    "P",
    "V",
    "A",
    "S",
    "I",
    "T",
    "U",
    "L",
    "o",
    "m",
    "t",
    "c",
    "D",
    "p",
    "i",
    "r",
    "k",
)


def render_index(records):
    """Render the APKINDEX control file of a set of package records."""
    blocks = []
    for record in sorted(records, key=lambda item: (item["P"], item["V"])):
        lines = []
        for key in INDEX_ORDER:
            value = record.get(key)
            if value not in (None, ""):
                lines.append(f"{key}:{value}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n\n"


def _add_tar_member(archive, name, payload, mtime):
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    info.mode = 0o644
    info.mtime = mtime
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    archive.addfile(info, io.BytesIO(payload))


def build_index(apk_dir, privkey, pubkey, signer="abuild-sign"):
    """Render and sign APKINDEX.tar.gz in apk_dir; return its path."""
    apk_dir = Path(apk_dir)
    privkey = Path(privkey)
    pubkey = Path(pubkey)
    if not privkey.is_file() or privkey.stat().st_size == 0:
        raise ResolveError(f"signing key is missing or empty: {privkey}")
    if not pubkey.is_file() or pubkey.stat().st_size == 0:
        raise ResolveError(f"signing public key is missing or empty: {pubkey}")
    apks = sorted(apk_dir.glob("*.apk"))
    if not apks:
        raise ResolveError(f"no .apk in {apk_dir}")
    index = render_index([parse_apk(path) for path in apks])
    archive_buffer = io.BytesIO()
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    with tarfile.open(
        fileobj=archive_buffer, mode="w", format=tarfile.GNU_FORMAT
    ) as archive:
        _add_tar_member(archive, "DESCRIPTION", b"Astraloid Steam packages\n", mtime)
        _add_tar_member(archive, "APKINDEX", index.encode("utf-8"), mtime)
    index_path = apk_dir / "APKINDEX.tar.gz"
    index_path.write_bytes(
        gzip.compress(archive_buffer.getvalue(), compresslevel=9, mtime=0)
    )
    try:
        result = subprocess.run(
            [signer, "-k", str(privkey), "-p", str(pubkey), str(index_path)],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        index_path.unlink(missing_ok=True)
        raise ResolveError(f"cannot run {signer}: {error}") from error
    if result.returncode != 0:
        index_path.unlink(missing_ok=True)
        detail = (result.stderr or result.stdout).strip()
        raise ResolveError(f"abuild-sign failed ({result.returncode}): {detail}")
    return index_path


def _fetcher_from_env():
    return UrllibFetcher(token=os.environ.get("GITHUB_TOKEN") or None)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Astraloid apk repository tooling")
    commands = parser.add_subparsers(dest="command", required=True)
    resolve = commands.add_parser(
        "resolve", help="resolve upstream versions and sources"
    )
    resolve.add_argument("recipes")
    resolve.add_argument("srcdest")
    index = commands.add_parser("index", help="render and sign APKINDEX.tar.gz")
    index.add_argument("apk_dir")
    index.add_argument("privkey")
    index.add_argument("pubkey")
    index.add_argument("--signer", default="abuild-sign")
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            versions = resolve_all(args.recipes, args.srcdest, _fetcher_from_env())
            for name, version in versions.items():
                print(f"{name}={version}")
        else:
            path = build_index(args.apk_dir, args.privkey, args.pubkey, args.signer)
            print(path)
    except ResolveError as error:
        print(f"apkrepo: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
