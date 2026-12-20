#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The apps module: preinstall the apps a caller declares, none of its own.

The declaration is a JSON array. Each entry is independent and gives the app
(name, package, license) and where its APK comes from: the latest release of a
GitHub repository (github, asset) or a fixed HTTPS URL (url, sha256,
license_url, license_sha256). apply resolves and downloads them, checks every
SHA-256 and license, and writes the Soong modules, permission files, notices
and product fragment into vendor/extra/<module>/. verify works offline from the
lock file apply wrote there.
"""

import fnmatch
import hashlib
import json
import os
import re
import struct
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

LOCK = "apps.lock.json"
API = "https://api.github.com"
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*$")
ASSET = re.compile(r"^[^/\s]+$")
SPDX = re.compile(r"^[A-Za-z0-9.+-]+$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
TAG = re.compile(r"^[A-Za-z0-9._+-]+$")
COMMON = ("name", "package", "license")
GITHUB = ("github", "asset")
DIRECT = ("url", "sha256", "license_url", "license_sha256")
LISTS = ("permissions", "privapp_permissions")


class AppsError(Exception):
    """The declaration, an upstream answer or a download cannot be used."""


def _https(url, where):
    if not isinstance(url, str) or urllib.parse.urlsplit(url).scheme != "https":
        raise AppsError(f"{where}: {url!r} is not an HTTPS URL")
    return url


def _match(pattern, value, where):
    if not isinstance(value, str) or not pattern.match(value):
        raise AppsError(f"{where}: {value!r} is not valid")
    return value


def check_entry(entry, where):
    """One declaration entry, refused unless every field is known and valid."""
    if not isinstance(entry, dict):
        raise AppsError(f"{where}: an app is not an object")
    _match(NAME, entry.get("name"), f"{where}: name")
    where = f"{where}: app {entry['name']}"
    if ("github" in entry) == ("url" in entry):
        raise AppsError(f"{where}: give exactly one of github, url")
    required = set(COMMON) | set(GITHUB if "github" in entry else DIRECT)
    missing = required - set(entry)
    unknown = set(entry) - required - set(LISTS) - {"privileged", "sha256"}
    if missing or unknown:
        raise AppsError(
            f"{where}: missing {sorted(missing)}, unknown {sorted(unknown)}"
        )
    _match(IDENTIFIER, entry["package"], f"{where}: package")
    _match(SPDX, entry["license"], f"{where}: license")
    if "github" in entry:
        _match(REPOSITORY, entry["github"], f"{where}: github")
        _match(ASSET, entry["asset"], f"{where}: asset")
    else:
        _https(entry["url"], where)
        _https(entry["license_url"], where)
        _match(SHA256, entry["license_sha256"], f"{where}: license_sha256")
    if "sha256" in entry:
        _match(SHA256, entry["sha256"], f"{where}: sha256")
    if not isinstance(entry.get("privileged", False), bool):
        raise AppsError(f"{where}: privileged must be true or false")
    for field in LISTS:
        values = entry.get(field, [])
        if not isinstance(values, list):
            raise AppsError(f"{where}: {field} must be a list")
        for value in values:
            _match(IDENTIFIER, value, f"{where}: {field}")
    if entry.get("privapp_permissions") and not entry.get("privileged"):
        raise AppsError(f"{where}: privapp_permissions needs privileged: true")
    return entry


def parse(text, where="--apps"):
    """The checked entries of a JSON declaration, names and packages unique."""
    try:
        entries = json.loads(text)
    except ValueError as error:
        raise AppsError(f"{where}: not JSON: {error}") from error
    if not isinstance(entries, list) or not entries:
        raise AppsError(f"{where}: a non-empty JSON array of apps is expected")
    for entry in entries:
        check_entry(entry, where)
    for field in ("name", "package"):
        values = [entry[field] for entry in entries]
        if len(set(values)) != len(values):
            raise AppsError(f"{where}: an app {field} is declared twice")
    return entries


def fetch(url, token=""):
    """The body of an HTTPS URL; the token is only ever sent to the GitHub API."""
    _https(url, "download")
    request = urllib.request.Request(url, headers={"User-Agent": "apps-module"})
    if token and url.startswith(f"{API}/"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        # nosec B310: the scheme is validated by _https() before the call, and the
        # final URL after redirects is checked by _https() before the body is read.
        with urllib.request.urlopen(request, timeout=600) as response:
            _https(response.geturl(), "redirect")
            return response.read()
    except (OSError, urllib.error.URLError) as error:
        raise AppsError(f"{url}: {error}") from error


def _api(get, path):
    try:
        data = json.loads(get(f"{API}/repos/{path}"))
    except ValueError as error:
        raise AppsError(f"{path}: unreadable API answer: {error}") from error
    if not isinstance(data, dict):
        raise AppsError(f"{path}: unexpected API answer")
    return data


def _checked(data, expected, what):
    found = hashlib.sha256(data).hexdigest()
    if found != expected:
        raise AppsError(f"{what}: SHA-256 is {found}, expected {expected}")
    return data


def resolve_github(entry, abi, get):
    """(version, asset URL, SHA-256, license bytes) of the latest release."""
    repo = entry["github"]
    release = _api(get, f"{repo}/releases/latest")
    tag = _match(TAG, release.get("tag_name"), f"{repo}: tag")
    pattern = entry["asset"].replace("{tag}", tag)
    if "{abi}" in pattern:
        if not abi:
            raise AppsError(f"{repo}: {pattern} needs the abi option")
        pattern = pattern.replace("{abi}", abi)
    assets = release.get("assets") or []
    selected = [a for a in assets if fnmatch.fnmatchcase(a.get("name", ""), pattern)]
    if len(selected) != 1:
        names = ", ".join(str(a.get("name")) for a in assets) or "none"
        raise AppsError(
            f"{repo}: {len(selected)} assets of {tag} match {pattern} ({names})"
        )
    published = str(selected[0].get("digest") or "").removeprefix("sha256:")
    pinned = entry.get("sha256", "")
    if published and pinned and published != pinned:
        raise AppsError(f"{repo}: the release digest is not the declared sha256")
    digest = published or pinned
    if not SHA256.match(digest):
        raise AppsError(
            f"{repo}: {tag} publishes no SHA-256 digest: declare sha256 yourself"
        )
    answer = _api(get, f"{repo}/license?ref={tag}")
    spdx = (answer.get("license") or {}).get("spdx_id")
    if spdx != entry["license"]:
        raise AppsError(f"{repo}: license is {spdx}, declared {entry['license']}")
    text = get(_https(answer.get("download_url"), f"{repo}: license"))
    blob = hashlib.sha1(b"blob %d\0" % len(text) + text, usedforsecurity=False)
    if blob.hexdigest() != answer.get("sha"):
        raise AppsError(f"{repo}: the license text does not match its blob hash")
    url = _https(selected[0].get("browser_download_url"), repo)
    return tag, url, digest, text


def inspect_apk(path, entry):
    """True when Soong's preprocessed checks report an issue on the APK
    (build/soong/scripts/check_prebuilt_presigned_apk.py): compressed native
    libraries or dex of a privileged app, or misaligned stored entries."""
    package = entry["package"]
    try:
        with zipfile.ZipFile(path) as apk, open(path, "rb") as raw:
            manifest = apk.read("AndroidManifest.xml")
            issues = False
            for info in apk.infolist():
                library = info.filename.startswith("lib/") and info.filename.endswith(
                    ".so"
                )
                if info.compress_type != zipfile.ZIP_STORED:
                    dex = info.filename.endswith(".dex") and entry.get("privileged")
                    issues = issues or bool(library or dex)
                    continue
                raw.seek(info.header_offset + 26)
                name_size, extra_size = struct.unpack("<HH", raw.read(4))
                start = info.header_offset + 30 + name_size + extra_size
                issues = issues or bool(start % (4096 if library else 4))
    except (OSError, KeyError, zipfile.BadZipFile, struct.error) as error:
        raise AppsError(f"{entry['name']}: not a usable APK: {error}") from error
    if not any(package.encode(codec) in manifest for codec in ("utf-8", "utf-16-le")):
        raise AppsError(
            f"{entry['name']}: package {package} is not in the APK manifest"
        )
    return issues


def _digest(path):
    """The SHA-256 of a file, "" when it does not exist."""
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def acquire(entry, dest, abi, get):
    """Download and check one app into dest; return its lock record."""
    name = entry["name"]
    if "github" in entry:
        version, url, digest, license_text = resolve_github(entry, abi, get)
        source = f"https://github.com/{entry['github']}/tree/{version}"
    else:
        version, url, digest = "", entry["url"], entry["sha256"]
        source = url
        license_text = _checked(
            get(entry["license_url"]), entry["license_sha256"], f"{name} license"
        )
    apk = dest / f"{name}.apk"
    if _digest(apk) != digest:
        apk.write_bytes(_checked(get(url), digest, f"{name} APK"))
    skip = inspect_apk(apk, entry)
    (dest / f"{name}-LICENSE.txt").write_bytes(license_text)
    return {
        "declared": entry,
        "version": version,
        "url": url,
        "source": source,
        "sha256": digest,
        "license_sha256": hashlib.sha256(license_text).hexdigest(),
        "skip_checks": skip,
    }


def _xml(root, body):
    lines = ['<?xml version="1.0" encoding="utf-8"?>', f"<{root}>", *body]
    return "\n".join([*lines, f"</{root}>"]) + "\n"


def _etc(name, src, sub_dir):
    return (
        f'prebuilt_etc {{\n    name: "{name}",\n    src: "{src}",\n'
        f'    filename_from_src: true,\n    sub_dir: "{sub_dir}",\n'
        "    product_specific: true,\n}\n"
    )


def _permission_file(kind, name, package, values):
    """(module name, XML text) of the default or privileged grants of one app."""
    root, tag, extra = {
        "default": ("exceptions", "exception", ' fixed="false"'),
        "privapp": ("permissions", "privapp-permissions", ""),
    }[kind]
    body = [f'    <{tag} package="{package}">']
    body += [f'        <permission name="{value}"{extra} />' for value in values]
    return f"{kind}-permissions-{name}", _xml(root, [*body, f"    </{tag}>"])


def _soong_app(record):
    entry = record["declared"]
    flags = {
        "skip_preprocessed_apk_checks": record["skip_checks"],
        "privileged": entry.get("privileged", False),
    }
    extra = "".join(f"    {flag}: true,\n" for flag, on in flags.items() if on)
    name = entry["name"]
    return (
        f'android_app_import {{\n    name: "{name}",\n    apk: "{name}.apk",\n'
        "    presigned: true,\n    preprocessed: true,\n"
        f"{extra}    dex_preopt: {{\n        enabled: false,\n    }},\n"
        "    product_specific: true,\n}\n"
    )


def generated(records):
    """{file name: text} of everything apply derives from the lock records."""
    files, packages = {}, []
    blueprint = ["// Generated by tools/apps_module.py. Do not edit.\n"]
    for record in records:
        entry = record["declared"]
        name, package = entry["name"], entry["package"]
        files[f"{name}-NOTICE.txt"] = (
            f"{name} ({package}) is redistributed unmodified under "
            f"{entry['license']}.\nCorresponding source: {record['source']}\n"
        )
        blueprint.append(_soong_app(record))
        folder = f"licenses/{name}"
        blueprint.append(_etc(f"{name}-license", f"{name}-LICENSE.txt", folder))
        blueprint.append(_etc(f"{name}-notice", f"{name}-NOTICE.txt", folder))
        packages += [name, f"{name}-license", f"{name}-notice"]
        for kind, field, sub_dir in (
            ("default", "permissions", "default-permissions"),
            ("privapp", "privapp_permissions", "permissions"),
        ):
            if not entry.get(field):
                continue
            module, text = _permission_file(kind, name, package, entry[field])
            files[f"{module}.xml"] = text
            blueprint.append(_etc(module, f"{module}.xml", sub_dir))
            packages.append(module)
    files["Android.bp"] = "\n".join(blueprint)
    lines = ["# Generated by tools/apps_module.py. Do not edit."]
    lines += [f"PRODUCT_PACKAGES += {package}" for package in packages]
    files["product.mk"] = "\n".join(lines) + "\n"
    return files


def read_lock(dest):
    """The lock records of an earlier apply, or [] when there is none."""
    path = Path(dest) / LOCK
    if not path.is_file():
        return []
    try:
        records = json.loads(path.read_text(encoding="utf-8"))["apps"]
        for record in records:
            check_entry(record["declared"], str(path))
    except (ValueError, KeyError, TypeError) as error:
        raise AppsError(f"{path}: unreadable lock: {error}") from error
    return records


def _outputs(records):
    files = {LOCK, *generated(records)}
    for record in records:
        name = record["declared"]["name"]
        files.update((f"{name}.apk", f"{name}-LICENSE.txt"))
    return files


def apply(dest, text, abi, get=None):
    """Write the module directory from a declaration (text), or from the one the
    lock already holds when text is empty. Return the app names."""
    dest = Path(dest)
    old = read_lock(dest)
    if text:
        entries = parse(text)
    elif old:
        entries = [record["declared"] for record in old]
    else:
        raise AppsError("no app declared: pass --apps with a JSON array")
    if get is None:
        token = os.environ.get("GITHUB_TOKEN", "")

        def get(url):
            return fetch(url, token)

    dest.mkdir(parents=True, exist_ok=True)
    records = [acquire(entry, dest, abi, get) for entry in entries]
    for name, content in generated(records).items():
        (dest / name).write_text(content, encoding="utf-8")
    lock = json.dumps({"apps": records}, indent=2) + "\n"
    (dest / LOCK).write_text(lock, encoding="utf-8")
    if old:
        for name in _outputs(old) - _outputs(records):
            (dest / name).unlink(missing_ok=True)
    return [entry["name"] for entry in entries]


def verify(dest, text=""):
    """Every difference between the module directory and its lock (offline)."""
    dest = Path(dest)
    records = read_lock(dest)
    if not records:
        return [f"{dest / LOCK}: missing: re-run apply"]
    problems = []
    if text and parse(text) != [record["declared"] for record in records]:
        problems.append(f"{dest / LOCK}: not the declared apps: re-run apply")
    for name, content in generated(records).items():
        path = dest / name
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            problems.append(f"{path}: missing or changed: re-run apply")
    for record in records:
        name = record["declared"]["name"]
        for path, digest in (
            (dest / f"{name}.apk", record["sha256"]),
            (dest / f"{name}-LICENSE.txt", record["license_sha256"]),
        ):
            if _digest(path) != digest:
                problems.append(f"{path}: missing or not the SHA-256 of the lock")
    return problems


def installed_paths(dest):
    """The APK paths a finished build must carry, relative to the product output."""
    paths = []
    for record in read_lock(dest):
        entry = record["declared"]
        folder = "priv-app" if entry.get("privileged") else "app"
        paths.append(f"product/{folder}/{entry['name']}/{entry['name']}.apk")
    return paths
