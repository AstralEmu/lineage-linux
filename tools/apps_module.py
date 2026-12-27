#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The apps module: a preconfigured Obtainium store, always Obtainium.

The declaration is a JSON object with three keys: sources, the HTTPS URLs of
the Obtainium export lists the store follows (validated here, fetched and
merged on the device daily by the obtainium-store service); apps, the
additional apps the caller wants listed in Obtainium, written in the layout
of Obtainium's app_data like the ROM list-entry helper writes them; and
shizuku, an optional flag that adds the Shizuku integration or, off, ships
nothing of it. apply resolves and downloads every redistriburated app (the
store, and Shizuku when the flag is on), checks every SHA-256 and license,
extracts the Shizuku server libraries, and writes the Soong modules, the
permission files, the notices, the sources list and the app entries into
vendor/extra/&lt;module&gt;. verify works offline from the lock file apply
wrote there.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

LOCK = "apps.lock.json"
SOURCES_FILE = "obtainium-sources.list"
APPS_DIR = "apps"
PATCH = "sepolicy-neverallows.patch"
API = "https://api.github.com"
MAX_SOURCES = 32
SOURCE_MAX_BYTES = 16 * 1024 * 1024
SHIZUKU_LIBS = ("libadb.so", "librish.so", "libshizuku.so")
CREDENTIAL = re.compile(r"(?i)(token|secret|key|pass|auth|credential|signature)")

# The store itself and, when the shizuku flag is on, its privileged-ADB
# service: the two apps this module redistributes. Every other app the
# caller names is only listed in Obtainium, which fetches and verifies it on
# the device.
OBTAINIUM = {
    "name": "Obtainium",
    "package": "dev.imranr.obtainium",
    "license": "GPL-3.0",
    "github": "ImranR98/Obtainium",
    "asset": "app-{abi}-release.apk",
    "permissions": ["android.permission.POST_NOTIFICATIONS"],
}
SHIZUKU = {
    "name": "moe.shizuku.privileged.api",
    "package": "moe.shizuku.privileged.api",
    "license": "Apache-2.0",
    "github": "thedjchi/Shizuku",
    "asset": "shizuku-{tag}.apk",
    "privileged": True,
    "extract_libs": list(SHIZUKU_LIBS),
}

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


def check_url(url, where):
    # A URL of the caller's lists: HTTPS, no credential anywhere in it.
    if not isinstance(url, str) or not 0 < len(url) <= 2048:
        raise AppsError(f"{where}: {url!r} is not an HTTPS URL")
    parts = urllib.parse.urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise AppsError(f"{where}: {url} is not an HTTPS URL or it carries credentials")
    if CREDENTIAL.search(parts.query or "") or CREDENTIAL.search(parts.fragment or ""):
        raise AppsError(f"{where}: {url} carries credentials")
    return url


def check_entry(entry, where):
    # One additional app: an Obtainium list entry, valid or refused.
    if not isinstance(entry, dict):
        raise AppsError(f"{where}: an app is not an object")
    _match(NAME, entry.get("name"), f"{where}: name")
    where = f"{where}: app {entry['name']}"
    if ("github" in entry) == ("url" in entry):
        raise AppsError(f"{where}: give exactly one of github, url")
    required = {"name", "package"} | ({"github"} if "github" in entry else {"url"})
    missing = required - set(entry)
    unknown = set(entry) - required - {"category"}
    if missing or unknown:
        raise AppsError(
            f"{where}: missing {sorted(missing)}, unknown {sorted(unknown)}"
        )
    if entry["package"] in (OBTAINIUM["package"], SHIZUKU["package"]):
        raise AppsError(
            f"{where}: {entry['package']} is reserved: the module ships it itself"
        )
    _match(IDENTIFIER, entry["package"], f"{where}: package")
    category = entry.get("category", "")
    if not isinstance(category, str) or len(category) > 64:
        raise AppsError(f"{where}: category")
    if category and not NAME.match(category):
        raise AppsError(f"{where}: category {category!r} is not valid")
    if "github" in entry:
        _match(REPOSITORY, entry["github"], f"{where}: github")
    else:
        check_url(entry["url"], f"{where}: url")
    return entry


def parse(text, where="--apps"):
    """The checked store declaration; absent keys mean the empty defaults."""
    try:
        value = json.loads(text)
    except ValueError as error:
        raise AppsError(f"{where}: not JSON: {error}") from error
    empty = {"sources": [], "apps": [], "shizuku": False}
    if not isinstance(value, dict):
        raise AppsError(
            f"{where}: an object with sources, apps and shizuku is expected"
        )
    unknown = set(value) - set(empty)
    if unknown:
        raise AppsError(f"{where}: unknown {sorted(unknown)}")
    sources = value.get("sources", [])
    entries = value.get("apps", [])
    shizuku = value.get("shizuku", False)
    if not isinstance(sources, list):
        raise AppsError(f"{where}: sources must be a list")
    if len(sources) > MAX_SOURCES:
        raise AppsError(f"{where}: more than {MAX_SOURCES} sources")
    seen = set()
    checked_sources = []
    for source in sources:
        if isinstance(source, str):
            check_url(source, f"{where}: source")
            key = source
        elif isinstance(source, dict) and set(source) == {"url", "sha256"}:
            check_url(source["url"], f"{where}: source")
            _match(SHA256, source["sha256"], f"{where}: source sha256")
            key = (source["url"], source["sha256"])
        else:
            raise AppsError(
                f"{where}: a source is a URL or an object of url and sha256"
            )
        if key in seen:
            raise AppsError(f"{where}: a source is given twice")
        seen.add(key)
        checked_sources.append(source)
    for entry_value in entries:
        check_entry(entry_value, where)
    packages = [entry["package"] for entry in entries]
    if len(set(packages)) != len(packages):
        raise AppsError(f"{where}: a package is declared twice")
    if not isinstance(shizuku, bool):
        raise AppsError(f"{where}: shizuku must be true or false")
    return {"sources": checked_sources, "apps": entries, "shizuku": shizuku}


def list_entry(entry):
    """One Obtainium entry, the layout of its app_data files, the way the
    ROM's list-entry helper writes them. No version in it: Obtainium
    resolves the latest stable release itself on the device."""
    github = entry.get("github")
    settings = {
        "includePrereleases": False,
        "fallbackToOlderReleases": True,
        "filterReleaseTitlesByRegEx": "",
        "filterReleaseNotesByRegEx": "",
        "verifyLatestTag": False,
        "sortMethodChoice": "date",
        "useLatestAssetDateAsReleaseDate": False,
        "releaseTitleAsVersion": False,
        "github-creds": "",
        "GHReqPrefix": "",
        "trackOnly": False,
        "versionExtractionRegEx": "",
        "matchGroupToUse": "",
        "versionDetection": True,
        "releaseDateAsVersion": False,
        "useVersionCodeAsOSVersion": False,
        "apkFilterRegEx": "",
        "invertAPKFilter": False,
        "autoApkFilterByArch": True,
        "appName": entry["name"],
        "appAuthor": "",
        "shizukuPretendToBeGooglePlay": False,
        "allowInsecure": False,
        "exemptFromBackgroundUpdates": False,
        "skipUpdateNotifications": False,
        "about": "",
        "refreshBeforeDownload": True,
        "includeZips": False,
        "zippedApkFilterRegEx": "",
    }
    url = f"https://github.com/{github}" if github else entry["url"]
    return {
        "id": entry["package"],
        "url": url,
        "author": github.split("/", 1)[0] if github else "",
        "name": entry["name"],
        "preferredApkIndex": 0,
        "additionalSettings": json.dumps(settings),
        "categories": [entry["category"]] if entry.get("category") else [],
        "allowIdChange": False,
        "overrideSource": "GitHub" if github else None,
        "installedVersion": None,
        "latestVersion": None,
        "apkUrls": "[]",
        "otherAssetUrls": "[]",
        "lastUpdateCheck": None,
        "pinned": False,
        "releaseDate": None,
        "changeLog": None,
        "releaseUrl": None,
        "pendingRepoRenameUrl": None,
    }


def fetch(url, token=""):
    """The body of an HTTPS URL; the token is only ever sent to the GitHub API."""
    _https(url, "download")
    request = urllib.request.Request(url, headers={"User-Agent": "apps-module"})
    if token and url.startswith(f"{API}/"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=600) as response:  # nosec B310: _https() checks the scheme before the call and the final URL after redirects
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


def acquire(entry, dest, abi, get, stem=""):
    # Download and check one app into dest; stem is the file name without
    # the extension when it is not the app name. The Shizuku libraries are
    # extracted from the verified APK and hashed into the record.
    stem = stem or entry["name"]
    if "github" in entry:
        version, url, digest, license_text = resolve_github(entry, abi, get)
        source = f"https://github.com/{entry['github']}/tree/{version}"
    else:
        version, url, digest = "", entry["url"], entry["sha256"]
        source = url
        license_text = _checked(
            get(entry["license_url"]), entry["license_sha256"], f"{stem} license"
        )
    apk_path = dest / f"{stem}.apk"
    if _digest(apk_path) != digest:
        apk_path.write_bytes(_checked(get(url), digest, f"{stem} APK"))
    skip = inspect_apk(apk_path, entry)
    (dest / f"{stem}-LICENSE.txt").write_bytes(license_text)
    libs = []
    for lib in entry.get("extract_libs", ()):
        target = dest / "shizuku-libs" / lib
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(apk_path) as archive:
                members = [
                    info
                    for info in archive.infolist()
                    if info.filename == f"lib/{abi}/{lib}"
                ]
            if len(members) != 1:
                raise AppsError(f"{stem}: the APK ships {len(members)} {lib} for {abi}")
            with (
                zipfile.ZipFile(apk_path) as archive,
                archive.open(members[0]) as zhandle,
            ):
                data = zhandle.read()
        except (OSError, KeyError, zipfile.BadZipFile) as error:
            raise AppsError(f"{stem}: cannot extract {lib}: {error}") from error
        target.write_bytes(data)
        target.chmod(0o644)
        libs.append({"name": lib, "sha256": hashlib.sha256(data).hexdigest()})
    record = {
        "declared": entry,
        "stem": stem,
        "version": version,
        "url": url,
        "source": source,
        "sha256": digest,
        "license_sha256": hashlib.sha256(license_text).hexdigest(),
        "skip_checks": skip,
    }
    if libs:
        record["libs"] = libs
    return record


def _xml(root, body):
    lines = ['<?xml version="1.0" encoding="utf-8"?>', f"<{root}>", *body]
    return "\n".join([*lines, f"</{root}>"]) + "\n"


def _etc(name, src, sub_dir, partition="product"):
    # The partition flag of soong installs the file on that partition; a
    # prebuilt without it lands on the system partition.
    flag = "    product_specific: true,\n" if partition == "product" else ""
    return (
        f'prebuilt_etc {{\n    name: "{name}",\n    src: "{src}",\n'
        f'    filename_from_src: true,\n    sub_dir: "{sub_dir}",\n' + flag + "}\n"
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
    # The android_app_import of one record; stem renames the installed APK.
    # The partition follows the app: the privileged app is the server-carrying
    # one, whose script loads the /system/lib64 libraries this module installs
    # beside it - an APK standing in /product would run in a classloader
    # namespace that cannot reach them (console cfaedd4, UnsatisfiedLinkError).
    # The store itself stays a product app, as before the module split.
    entry = record["declared"]
    stem = record.get("stem", entry["name"])
    flags = {
        "skip_preprocessed_apk_checks": record["skip_checks"],
        "privileged": entry.get("privileged", False),
    }
    partition = "system" if entry.get("privileged") else "product"
    flag = "    product_specific: true,\n" if partition == "product" else ""
    extra = "".join(f"    {key}: true,\n" for key, on in flags.items() if on)
    filename = f'    filename: "{stem}.apk",\n' if stem != entry["name"] else ""
    head = (
        f'android_app_import {{\n    name: "{entry["name"]}",\n    apk: "{stem}.apk",\n'
    )
    return head + (
        "    presigned: true,\n    preprocessed: true,\n"
        + filename
        + extra
        + "    dex_preopt: {\n        enabled: false,\n    },\n"
        + flag
        + "}\n"
    )


def _sources_text(sources):

    # The sources file of the store: one list per line, SHA256-prefixed
    # when the caller pinned the content.
    lines = [
        (
            "# Generated by tools/apps_module.py. The obtainium-store service"
            "# fetches, validates and merges each of these Obtainium lists"
            "# (modules/apps/README.md). One per line; SHA256 <hex> pins the content."
        ),
    ]
    for source in sources:
        lines.append(
            f"SHA256 {source['sha256']} {source['url']}"
            if isinstance(source, dict)
            else source
        )
    return "\n".join(lines) + "\n"


def generated(records, declaration):
    # {file name: text} of everything apply derives from the lock records.
    files, packages = {}, []
    blueprint = ["// Generated by tools/apps_module.py. Do not edit.\n"]
    for record in records:
        entry = record["declared"]
        name, package = entry["name"], entry["package"]
        stem = record.get("stem", name)
        files[f"{stem}-NOTICE.txt"] = (
            f"{name} ({package}) is redistributed unmodified under "
            f"{entry['license']}.\nCorresponding source: {record['source']}\n"
        )
        blueprint.append(_soong_app(record))
        folder = f"licenses/{name}"
        blueprint.append(_etc(f"{stem}-license", f"{stem}-LICENSE.txt", folder))
        blueprint.append(_etc(f"{stem}-notice", f"{stem}-NOTICE.txt", folder))
        packages += [name, f"{stem}-license", f"{stem}-notice"]
        for kind, field, sub_dir in (
            ("default", "permissions", "default-permissions"),
            ("privapp", "privapp_permissions", "permissions"),
        ):
            if not entry.get(field):
                continue
            module, text = _permission_file(kind, name, package, entry[field])
            files[f"{module}.xml"] = text
            # A privapp permissions file stands on the partition of the APK
            # that declares the permission; the server's partition above.
            partition = "system" if kind == "privapp" else "product"
            blueprint.append(_etc(module, f"{module}.xml", sub_dir, partition))
            packages.append(module)
    shizuku = next(
        (record for record in records if record["declared"] == SHIZUKU),
        None,
    )
    if shizuku is not None:
        for module, stem in (
            ("shizuku_libadb", "libadb"),
            ("shizuku_librish", "librish"),
            ("shizuku_libshizuku", "libshizuku"),
        ):
            blueprint.append(
                f'cc_prebuilt_library_shared {{\n    name: "{module}",\n    stem: "{stem}",\n'
                f'    srcs: ["shizuku-libs/{stem}.so"],\n'
                '    compile_multilib: "64",\n'
                '    shared_libs: ["libc", "libdl", "liblog", "libm"],\n'
                "    strip: {\n        none: true,\n    },\n}\n"
            )
            packages.append(module)
        module, text = _permission_file(
            "default",
            "shizuku",
            OBTAINIUM["package"],
            ["moe.shizuku.manager.permission.API_V23"],
        )
        files[f"{module}.xml"] = text
        blueprint.append(_etc(module, f"{module}.xml", "default-permissions"))
        packages.append(module)
        module, text = _permission_file(
            "privapp",
            "shizuku",
            SHIZUKU["package"],
            ["android.permission.WRITE_SECURE_SETTINGS"],
        )
        files[f"{module}.xml"] = text
        # The privapp permissions stand on the partition of the APK that
        # declares the permission: the module's server-carrying app above.
        blueprint.append(_etc(module, f"{module}.xml", "permissions", "system"))
        packages.append(module)
        for src, module in (
            ("Shizuku-LICENSE.txt", "Shizuku-LICENSE"),
            ("shizuku/Shizuku-API-LICENSE.txt", "Shizuku-API-LICENSE"),
            ("shizuku/Shizuku-NOTICE", "Shizuku-NOTICE"),
        ):
            blueprint.append(_etc(module, src, "licenses/shizuku"))
            packages.append(module)
        packages.append("shizuku-server")
    # The device-side helpers the store always ships.
    packages += [
        "obtainium-store",
        "obtainium-parse",
        "obtainium-prefs",
        "obtainium-prefs-defaults",
    ]
    files["Android.bp"] = "\n".join(blueprint)
    if declaration["sources"]:
        blueprint.append(_etc("obtainium-sources", SOURCES_FILE, "obtainium"))
        packages.append("obtainium-sources")
        files[SOURCES_FILE] = _sources_text(declaration["sources"])
    for entry in declaration["apps"]:
        module = f"obtainium-apps-{entry['package']}"
        blueprint.append(
            _etc(module, f"{APPS_DIR}/{entry['package']}.json", "obtainium/apps")
        )
        packages.append(module)
        files[f"{APPS_DIR}/{entry['package']}.json"] = (
            json.dumps(list_entry(entry)) + "\n"
        )
    files["Android.bp"] = "\n".join(blueprint)
    lines = ["# Generated by tools/apps_module.py. Do not edit."]
    lines += [f"PRODUCT_PACKAGES += {package}" for package in packages]
    files["product.mk"] = "\n".join(lines) + "\n"
    return files


def _read_lock_file(dest):
    # (declaration, records) of an earlier apply; ([], []) when none exists.
    path = Path(dest) / LOCK
    if not path.is_file():
        return {"sources": [], "apps": [], "shizuku": False}, [], ""
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
        declaration = {
            "sources": lock["sources"],
            "apps": lock["apps"],
            "shizuku": lock["shizuku"],
        }
        recorded = lock.get("abi", "")
        if recorded and not isinstance(recorded, str):
            raise TypeError("not an abi the lock records")
        records = lock["records"]
        if (
            not isinstance(declaration["sources"], list)
            or not isinstance(declaration["apps"], list)
            or not isinstance(declaration["shizuku"], bool)
        ):
            raise TypeError("not this module's lock")
        for record in records:
            # The redistributed apps are the two built-ins, nothing else.
            if record["declared"] not in (OBTAINIUM, SHIZUKU):
                raise ValueError("not this module's apps")
    except (ValueError, KeyError, TypeError) as error:
        raise AppsError(f"{path}: unreadable lock: {error}") from error
    return declaration, records, recorded and recorded or ""


def read_lock(dest):
    # The app records of an earlier apply, or [] when there is none.
    return _read_lock_file(Path(dest))[1]


def _outputs(records, declaration):
    # The module files apply owns, for the cleanup of a re-run.
    files = {LOCK, *generated(records, declaration)}
    for record in records:
        stem = record.get("stem", record["declared"]["name"])
        files.update((f"{stem}.apk", f"{stem}-LICENSE.txt"))
        files.update(f"shizuku-libs/{lib['name']}" for lib in record.get("libs", ()))
    return files


def _patch_state(tree, patch):
    # applied, off, mixed or notree (no system/sepolicy checkout), for a patch.
    sepolicy = Path(tree) / "system/sepolicy"
    if not (sepolicy / ".git").is_dir():
        return "notree"
    devnull = subprocess.DEVNULL
    reversed_check = subprocess.run(
        ["git", "-C", str(sepolicy), "apply", "-R", "--check", str(patch)],
        check=False,
        stdout=devnull,
        stderr=devnull,
    ).returncode
    if reversed_check == 0:
        return "applied"
    forward = subprocess.run(
        ["git", "-C", str(sepolicy), "apply", "--check", str(patch)],
        check=False,
        stdout=devnull,
        stderr=devnull,
    ).returncode
    return "off" if forward == 0 else "mixed"


def _apply_sepolicy(tree, dest):
    # The neverallow patch the prefs helper needs, idempotent.
    patch = Path(dest) / PATCH
    if not patch.is_file():
        return
    state = _patch_state(tree, patch)
    if state == "off":
        subprocess.run(
            ["git", "-C", str(Path(tree) / "system/sepolicy"), "apply", str(patch)],
            check=True,
        )
    elif state == "mixed":
        raise AppsError(
            f"{patch}: partially applied: restore it first (sepolicy-restore)"
        )


def _add_path(names, field):
    """The diff field (a/X or b/X) appended when it names a new real path."""
    name = field[2:]
    if name != "dev/null" and name not in names:
        names.append(name)
    return names


def _patch_files(patch):
    """The paths a diff names, relative to the root of the diff. A quoted
    path of a header the parser cannot split is skipped, and so is the
    dev/null side of a deletion."""
    names = []
    for line in patch.read_text(encoding="utf-8").splitlines():
        if not line.startswith("diff --git "):
            continue
        fields = line.split()
        if len(fields) != 4:
            continue
        names = _add_path(names, fields[2])
        names = _add_path(names, fields[3])
    return names


def sepolicy_restore(tree, dest=""):
    """Take the neverallow patch off system/sepolicy; safe when it is off.

    A tree whose state the patch can neither reverse nor reapply (the
    by-file restore of another patch layer on the same files left part of
    it) restores itself unattended: the files the patch names go to their
    checked-out state and the file contents only the patch introduces are
    removed. Only the files the patch names are touched, so a leftover of
    another patch layer survives. The reset is verified: a half state the
    by-file reset cannot clear (a diff header it cannot parse kept its
    hunks) is an error, never a claim of success."""
    tree = Path(tree)
    patch = (Path(dest) if dest else tree / "vendor/extra/apps") / PATCH
    if not (tree / "system/sepolicy/.git").is_dir():
        return "no system/sepolicy checkout in the tree"
    if not patch.is_file():
        return "no patch in the module directory"
    state = _patch_state(tree, patch)
    if state == "applied":
        subprocess.run(
            ["git", "-C", str(tree / "system/sepolicy"), "apply", "-R", str(patch)],
            check=True,
        )
        return "restored"
    if state == "mixed":
        root = tree / "system/sepolicy"
        checkout, created = [], []
        for name in _patch_files(patch):
            found = subprocess.run(
                ["git", "-C", str(root), "cat-file", "-e", f"HEAD:{name}"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if found.returncode == 0:
                checkout.append(name)
            else:
                created.append(name)
        if checkout:
            subprocess.run(
                ["git", "-C", str(root), "checkout", "-q", "HEAD", "--", *checkout],
                check=True,
            )
        for name in created:
            (root / name).unlink(missing_ok=True)
        state = _patch_state(tree, patch)
        if state == "mixed":
            raise AppsError(
                f"{patch}: partially applied, the by-file reset cannot clear it"
            )
        return "restored by file"
    return f"nothing to restore ({state})"


def recorded_abi(dest):
    """The abi the latest apply resolved, recorded in the lock; "" when no
    apply recorded one (the caller's own answer stands)."""
    dest = Path(dest) / LOCK
    if not dest.is_file():
        return ""
    try:
        recorded = json.loads(dest.read_text(encoding="utf-8")).get("abi", "")
    except ValueError:
        return ""
    return recorded if isinstance(recorded, str) else ""


def apply(dest, text, abi, get=None):
    # Write the module directory from a store declaration (text), or from the
    # one the lock already holds when text is empty. Return the app names.
    # The abi argument resolved (never auto: the caller passes the answer the
    # build or the tree or this lock gave) is recorded in the lock, so an
    # apply or verify beside the build reuses it without guessing again.
    dest = Path(dest)
    old_declaration, old, recorded = _read_lock_file(dest)
    if text:
        declaration = parse(text)
    elif old:
        declaration = old_declaration
    else:
        raise AppsError("no declaration: pass --apps with the store JSON")
    recorded = recorded_abi(dest) if not abi else abi
    if get is None:
        token = os.environ.get("GITHUB_TOKEN", "")

        def get(url):
            return fetch(url, token)

    dest.mkdir(parents=True, exist_ok=True)
    records = [acquire(OBTAINIUM, dest, abi, get)]
    if declaration["shizuku"]:
        records.append(acquire(SHIZUKU, dest, abi, get, stem="Shizuku"))
    for name, content in generated(records, declaration).items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    lock = (
        json.dumps(
            {
                "abi": recorded,
                "sources": declaration["sources"],
                "apps": declaration["apps"],
                "shizuku": declaration["shizuku"],
                "records": records,
            },
            indent=2,
        )
        + "\n"
    )
    (dest / LOCK).write_text(lock, encoding="utf-8")
    if old:
        stale = _outputs(old, old_declaration) - _outputs(records, declaration)
        for name in stale:
            (dest / name).unlink(missing_ok=True)
        libs = dest / "shizuku-libs"
        if libs.is_dir() and any(name.startswith("shizuku-libs/") for name in stale):
            libs.rmdir()
    # The tree root: _patch_state reads <tree>/system/sepolicy.
    _apply_sepolicy(dest.parent.parent.parent, dest)
    return [record["declared"]["name"] for record in records]


def verify(dest, text=""):
    # Every difference between the module directory and its lock (offline).
    dest = Path(dest)
    declaration, records, _recorded = _read_lock_file(dest)
    if not records:
        return [f"{dest / LOCK}: missing: re-run apply"]
    problems = []
    if text and parse(text) != declaration:
        problems.append(f"{dest / LOCK}: not the declared store: re-run apply")
    for name, content in generated(records, declaration).items():
        path = dest / name
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            problems.append(f"{path}: missing or changed: re-run apply")
    for record in records:
        stem = record.get("stem", record["declared"]["name"])
        for path, digest in (
            (dest / f"{stem}.apk", record["sha256"]),
            (dest / f"{stem}-LICENSE.txt", record["license_sha256"]),
        ):
            if _digest(path) != digest:
                problems.append(f"{path}: missing or not the SHA-256 of the lock")
        for lib in record.get("libs", ()):
            path = dest / "shizuku-libs" / lib["name"]
            if _digest(path) != lib["sha256"]:
                problems.append(f"{path}: missing or not the SHA-256 of the lock")
    patch = dest / PATCH
    if patch.is_file():
        state = _patch_state(dest.parent.parent.parent, patch)
        if state in ("off", "mixed"):
            problems.append(f"{patch}: not applied to the tree: re-run apply")
    return problems


def installed_paths(dest):
    # The APK paths a finished build must carry, relative to the output.
    # The partition follows the app (the server-carrying privileged one on
    # the system partition, beside its libraries; the store in product).
    paths = []
    for record in read_lock(dest):
        entry = record["declared"]
        stem = record.get("stem", entry["name"])
        folder = "priv-app" if entry.get("privileged") else "app"
        partition = "system" if entry.get("privileged") else "product"
        paths.append(f"{partition}/{folder}/{entry['name']}/{stem}.apk")
    return paths


def main(argv=None):
    # The command line the stack's use tooling calls before a repo sync:
    # restoring the neverallow patch the apps module applies at build time.
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    restore = commands.add_parser("sepolicy-restore")
    restore.add_argument("--tree", required=True)
    restore.add_argument("--dest", default="")
    args = parser.parse_args(argv)
    # sepolicy_restore never raises: the command answers with its state line.
    print(sepolicy_restore(args.tree, args.dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
