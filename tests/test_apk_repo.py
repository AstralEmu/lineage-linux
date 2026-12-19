# SPDX-License-Identifier: Apache-2.0
"""Offline tests of the Steam apk repository: resolution, index rendering,
recipe invariants and workflow guard rails.

No network, no abuild and no arm64 binary is needed: upstream answers are
fixtures, sources are fixture bytes, and abuild-sign is a stub script.
"""

import base64
import gzip
import hashlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_DIR = ROOT / "apk-repo"
SPEC = importlib.util.spec_from_file_location("apkrepo", REPO_DIR / "apkrepo.py")
apkrepo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(apkrepo)

FEX_TARBALL = b"fex-source-fixture"
FMT_TARBALL = b"fmt-source-fixture"
VIXL_TARBALL = b"vixl-source-fixture"
SDK_TARBALL = b"sdk-sysroot-fixture"
SLR_TARBALL = b"steamlinuxruntime-fixture"

FEX_TAG = "FEX-2612.1"
FEX_VERSION = "2612.1"
FEX_COMMIT = "b" * 40
FMT_SHA = "c" * 40
VIXL_SHA = "d" * 40
STEAMRT_VERSION = "4.0.20261110.268882"
LAUNCHER_VERSION = "1.0.0.87"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def sha512(data):
    return hashlib.sha512(data).hexdigest()


def fex_urls():
    fmt_url = f"https://github.com/fmtlib/fmt/archive/{FMT_SHA}.tar.gz"
    vixl_url = f"https://github.com/FEX-Emu/vixl/archive/{VIXL_SHA}.tar.gz"
    sdk_url = apkrepo.STEAMRT_BASE + "/" + apkrepo.SDK_TARBALL
    return {
        "fex": f"https://github.com/FEX-Emu/FEX/archive/refs/tags/{FEX_TAG}.tar.gz",
        "fmt": fmt_url,
        "vixl": vixl_url,
        "sdk": sdk_url,
    }


def fex_responses():
    urls = fex_urls()
    sums = f"{sha256(SDK_TARBALL)}  {apkrepo.SDK_TARBALL}\n{sha256(SLR_TARBALL)}  {apkrepo.SLR_TARBALL}\n"
    gitmodules = (
        '[submodule "External/vixl"]\n'
        "\tpath = External/vixl\n"
        "\turl = https://github.com/FEX-Emu/vixl.git\n"
        '[submodule "External/fmt"]\n'
        "\tpath = External/fmt\n"
        "\turl = https://github.com/fmtlib/fmt.git\n"
    )
    releases = f"{apkrepo.GITHUB_API}/repos/FEX-Emu/FEX/releases/latest"
    ref = f"{apkrepo.GITHUB_API}/repos/FEX-Emu/FEX/git/ref/tags/{FEX_TAG}"
    tag_object = "{}/repos/FEX-Emu/FEX/git/tags/{}".format(apkrepo.GITHUB_API, "a" * 40)
    tree = f"{apkrepo.GITHUB_API}/repos/FEX-Emu/FEX/git/trees/{FEX_TAG}?recursive=1"
    raw = f"https://raw.githubusercontent.com/FEX-Emu/FEX/{FEX_TAG}/.gitmodules"
    responses = {
        releases: f'{{"tag_name": "{FEX_TAG}"}}',
        ref: '{"object": {"type": "tag", "sha": "%s"}}' % ("a" * 40),
        tag_object: f'{{"object": {{"type": "commit", "sha": "{FEX_COMMIT}"}}}}',
        tree: (
            '{{"truncated": false, "tree": ['
            '{{"path": "External/vixl", "mode": "160000", "sha": "{}"}},'
            '{{"path": "External/fmt", "mode": "160000", "sha": "{}"}},'
            '{{"path": "README.md", "mode": "100644", "sha": "{}"}}]}}'.format(
                VIXL_SHA, FMT_SHA, "e" * 40
            )
        ),
        raw: gitmodules,
        apkrepo.STEAMRT_BASE + "/VERSION.txt": STEAMRT_VERSION + "\n",
        apkrepo.STEAMRT_BASE + "/SHA256SUMS": sums,
        apkrepo.STEAM_LISTING: (
            '<a href="steam_1.0.0.9.tar.gz">x</a>\n'
            '<a href="steam_1.0.0.10.tar.gz">x</a>\n'
            '<a href="steam_1.0.0.87.tar.gz">x</a>\n'
            '<a href="steam_latest.tar.gz">x</a>\n'
        ),
    }
    files = {
        urls["fex"]: FEX_TARBALL,
        urls["fmt"]: FMT_TARBALL,
        urls["vixl"]: VIXL_TARBALL,
        urls["sdk"]: SDK_TARBALL,
        apkrepo.STEAMRT_BASE + "/" + apkrepo.SLR_TARBALL: SLR_TARBALL,
    }
    return responses, files


class FixtureFetcher:
    def __init__(self, responses, files):
        self.responses = responses
        self.files = files
        self.calls = []

    def get(self, url):
        self.calls.append(("get", url))
        if url not in self.responses:
            raise AssertionError(f"unexpected URL: {url}")
        return self.responses[url].encode("utf-8")

    def download(self, url, dest):
        self.calls.append(("download", url))
        if url not in self.files:
            raise AssertionError(f"unexpected download: {url}")
        data = self.files[url]
        Path(dest).write_bytes(data)
        return sha512(data), sha256(data)


def tar_bytes(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, payload in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def gzip_member(raw):
    return gzip.compress(raw, compresslevel=1, mtime=0)


def make_apk(fields, signed=True, depend=()):
    lines = ["pkgname = {}".format(fields["pkgname"])]
    for key, value in fields.items():
        if key != "pkgname":
            lines.append(f"{key} = {value}")
    for item in depend:
        lines.append(f"depend = {item}")
    control = tar_bytes({"./.PKGINFO": ("\n".join(lines) + "\n").encode("utf-8")})
    data = tar_bytes({"./usr/bin/tool": b"payload"})
    control_member = gzip_member(control)
    data_member = gzip_member(data)
    signature = gzip_member(tar_bytes({".SIGN.RSA.astraloid.rsa.pub": b"signature"}))
    body = control_member + data_member
    if signed:
        body = signature + body
    return body, control_member


class ResolutionTest(unittest.TestCase):
    def test_decode_body_handles_content_encoding(self):
        plain = b"<html>listing</html>"
        self.assertEqual(apkrepo.decode_body(plain, None), plain)
        self.assertEqual(apkrepo.decode_body(plain, "identity"), plain)
        zipped = gzip.compress(plain)
        self.assertEqual(apkrepo.decode_body(zipped, "gzip"), plain)
        with self.assertRaisesRegex(apkrepo.ResolveError, "Content-Encoding"):
            apkrepo.decode_body(plain, "br")

    def test_rendered_block_round_trips_through_sh(self):

        pairs = [
            ("pkgver", "2612.1"),
            (
                "source",
                (
                    "a-1.tar.gz::https://example.invalid/a-1.tar.gz\n"
                    "sub-x-2.tar.gz::https://example.invalid/x-2.tar.gz"
                ),
            ),
            ("sha512sums", "ab  a-1.tar.gz\ncd  sub-x-2.tar.gz"),
            ("odd", 'a "quoted" $value `and` \\ backslash'),
        ]
        block = apkrepo.render_block(pairs)
        script = block + "\n"
        for key, _ in pairs:
            script += 'printf "%s\\n" "$' + key + '"\n'
        result = subprocess.run(
            ["/bin/sh", "-c", script], check=False, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "2612.1")
        self.assertEqual(lines[1:3], pairs[1][1].splitlines())
        self.assertEqual(lines[3:5], pairs[2][1].splitlines())
        self.assertEqual(lines[5], pairs[3][1])

    def test_fex_tag_must_be_a_release_tag(self):
        self.assertEqual(apkrepo.parse_fex_tag("FEX-2612.1"), "2612.1")
        for bad in ("", "2612.1", "FEX-", "FEX-abc", "FEX-2612.1-rc1"):
            with self.assertRaises(apkrepo.ResolveError):
                apkrepo.parse_fex_tag(bad)

    def test_steamrt_version_and_checksums(self):
        self.assertEqual(
            apkrepo.parse_steamrt_version(STEAMRT_VERSION + "\n"), STEAMRT_VERSION
        )
        for bad in ("", "4.0\n", "4.0.2026.1"):
            with self.assertRaises(apkrepo.ResolveError):
                apkrepo.parse_steamrt_version(bad)
        sums = apkrepo.parse_sha256sums(
            "{}  a.tar.gz\n{} *b.tar.gz\n".format("1" * 64, "2" * 64)
        )
        self.assertEqual(sums, {"a.tar.gz": "1" * 64, "b.tar.gz": "2" * 64})
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.parse_sha256sums("not-a-hash  a.tar.gz\n")

    def test_submodule_sources_are_built_from_tree_and_gitmodules(self):
        tree = {
            "truncated": False,
            "tree": [
                {"path": "External/vixl", "mode": "160000", "sha": VIXL_SHA},
                {"path": "External/fmt", "mode": "160000", "sha": FMT_SHA},
                {"path": "README.md", "mode": "100644", "sha": "e" * 40},
            ],
        }
        modules = apkrepo.parse_gitmodules(
            fex_responses()[0][
                f"https://raw.githubusercontent.com/FEX-Emu/FEX/{FEX_TAG}/.gitmodules"
            ]
        )
        sources = apkrepo.submodule_sources(tree, modules)
        self.assertEqual(
            [s["path"] for s in sources], ["External/fmt", "External/vixl"]
        )
        fmt = sources[0]
        self.assertEqual(fmt["alias"], f"sub-External__fmt-{FMT_SHA}.tar.gz")
        self.assertEqual(
            fmt["url"], f"https://github.com/fmtlib/fmt/archive/{FMT_SHA}.tar.gz"
        )
        self.assertEqual(fmt["repo_dir"], f"fmt-{FMT_SHA}")
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.submodule_sources(tree, {})
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.submodule_sources({"truncated": True, "tree": []}, modules)

    def test_non_https_submodule_is_refused(self):
        tree = {"tree": [{"path": "x", "mode": "160000", "sha": FMT_SHA}]}
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.submodule_sources(tree, {"x": "git://example.invalid/x.git"})

    def test_steam_launcher_version_is_numeric_max(self):
        listing = fex_responses()[0][apkrepo.STEAM_LISTING]
        self.assertEqual(apkrepo.steam_launcher_version(listing), LAUNCHER_VERSION)
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.steam_launcher_version("<html>nothing</html>")

    def test_resolve_fex_renders_sources_and_sums(self):
        responses, files = fex_responses()
        fetcher = FixtureFetcher(responses, files)
        with tempfile.TemporaryDirectory() as tmp:
            result = apkrepo.resolve_fex(fetcher, tmp)
            self.assertEqual(result["pkgver"], FEX_VERSION)
            block = result["block"]
            self.assertIn(f"pkgver={FEX_VERSION}", block)
            self.assertIn(f"_fecommit={FEX_COMMIT}", block)
            self.assertIn(f"_sdkver={STEAMRT_VERSION}", block)
            urls = fex_urls()
            self.assertIn(
                "{}::{}".format(f"FEX-{FEX_VERSION}.tar.gz", urls["fex"]), block
            )
            self.assertIn(
                "sub-External__fmt-{}.tar.gz::{}".format(FMT_SHA, urls["fmt"]), block
            )
            self.assertIn("steamrt4-sdk-sysroot.tar.gz::{}".format(urls["sdk"]), block)
            for alias, data in (
                (f"FEX-{FEX_VERSION}.tar.gz", FEX_TARBALL),
                (f"sub-External__fmt-{FMT_SHA}.tar.gz", FMT_TARBALL),
                ("steamrt4-sdk-sysroot.tar.gz", SDK_TARBALL),
            ):
                self.assertIn(f"{sha512(data)}  {alias}", block)
                self.assertEqual((Path(tmp) / alias).read_bytes(), data)
            self.assertEqual(
                result["submap"],
                f"External/fmt fmt-{FMT_SHA} sub-External__fmt-{FMT_SHA}.tar.gz\n"
                f"External/vixl vixl-{VIXL_SHA} sub-External__vixl-{VIXL_SHA}.tar.gz\n",
            )
            downloads = [url for kind, url in fetcher.calls if kind == "download"]
            self.assertEqual(len(downloads), len(set(downloads)))

    def test_resolve_fex_rejects_a_bad_valve_checksum(self):
        responses, files = fex_responses()
        files[apkrepo.STEAMRT_BASE + "/" + apkrepo.SDK_TARBALL] = b"tampered"
        fetcher = FixtureFetcher(responses, files)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(apkrepo.ResolveError, "SHA-256 mismatch"):
                apkrepo.resolve_fex(fetcher, tmp)
            self.assertFalse((Path(tmp) / "steamrt4-sdk-sysroot.tar.gz").exists())

    def test_cached_source_is_reused_and_rehashed(self):
        responses, files = fex_responses()
        with tempfile.TemporaryDirectory() as tmp:
            fetcher = FixtureFetcher(responses, files)
            apkrepo.resolve_fex(fetcher, tmp)
            downloads = [call for call in fetcher.calls if call[0] == "download"]
            apkrepo.resolve_fex(fetcher, tmp)
            self.assertEqual(
                [call for call in fetcher.calls if call[0] == "download"], downloads
            )

    def test_stale_cached_source_is_replaced_when_checksum_changes(self):
        responses, files = fex_responses()
        url = apkrepo.STEAMRT_BASE + "/" + apkrepo.SDK_TARBALL
        with tempfile.TemporaryDirectory() as tmp:
            stale = Path(tmp) / "steamrt4-sdk-sysroot.tar.gz"
            stale.write_bytes(b"previous steamrt release")
            fetcher = FixtureFetcher(responses, files)
            result = apkrepo.resolve_fex(fetcher, tmp)
            self.assertIn(("download", url), fetcher.calls)
            self.assertEqual(stale.read_bytes(), SDK_TARBALL)
            self.assertIn(sha512(SDK_TARBALL), result["block"])
        responses, files = fex_responses()
        files[url] = b"tampered"
        with tempfile.TemporaryDirectory() as tmp:
            stale = Path(tmp) / "steamrt4-sdk-sysroot.tar.gz"
            stale.write_bytes(b"previous steamrt release")
            fetcher = FixtureFetcher(responses, files)
            with self.assertRaisesRegex(apkrepo.ResolveError, "SHA-256 mismatch"):
                apkrepo.resolve_fex(fetcher, tmp)
            self.assertFalse(stale.exists())

    def test_resolve_all_rewrites_only_the_resolved_block(self):
        responses, files = fex_responses()
        with tempfile.TemporaryDirectory() as tmp:
            recipes = Path(tmp) / "recipes"
            for pkg in ("fex-emu", "steam-runtime-arm64", "steam"):
                shutil.copytree(REPO_DIR / pkg, recipes / pkg)
            before = {
                pkg: (recipes / pkg / "APKBUILD").read_text()
                for pkg in ("fex-emu", "steam-runtime-arm64", "steam")
            }
            fetcher = FixtureFetcher(responses, files)
            versions = apkrepo.resolve_all(recipes, Path(tmp) / "srcdest", fetcher)
            self.assertEqual(
                versions,
                {
                    "fex-emu": FEX_VERSION,
                    "steam-runtime-arm64": STEAMRT_VERSION,
                    "steam": "1.0.0.87",
                },
            )
            for pkg, original in before.items():
                text = (recipes / pkg / "APKBUILD").read_text()
                self.assertEqual(text.count(apkrepo.MARK_BEGIN), 1)
                self.assertEqual(text.count(apkrepo.MARK_END), 1)
                self.assertEqual(
                    text.split(apkrepo.MARK_BEGIN)[0],
                    original.split(apkrepo.MARK_BEGIN)[0],
                )
                self.assertTrue(text.endswith(original.split(apkrepo.MARK_END)[1]))
            fex_text = (recipes / "fex-emu" / "APKBUILD").read_text()
            self.assertIn(f"pkgver={FEX_VERSION}", fex_text)
            self.assertTrue((recipes / "fex-emu" / "submodules.map").is_file())
            steam_text = (recipes / "steam" / "APKBUILD").read_text()
            self.assertIn(f"pkgver={LAUNCHER_VERSION}", steam_text)
            self.assertNotIn(f"pkgver={LAUNCHER_VERSION}", before["steam"])
            runtime_text = (recipes / "steam-runtime-arm64" / "APKBUILD").read_text()
            self.assertIn(apkrepo.SLR_TARBALL, runtime_text)
            first = fex_text
            apkrepo.resolve_all(recipes, Path(tmp) / "srcdest", fetcher)
            self.assertEqual((recipes / "fex-emu" / "APKBUILD").read_text(), first)

    def test_rewrite_requires_one_marker_pair(self):
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.rewrite_apkbuild("no markers\n", "pkgver=1")
        with self.assertRaises(apkrepo.ResolveError):
            apkrepo.rewrite_apkbuild(
                f"{apkrepo.MARK_END}\n{apkrepo.MARK_BEGIN}\n{apkrepo.MARK_END}\n",
                "x",
            )


ALPHA_FIELDS = {
    "pkgname": "alpha",
    "pkgver": "1.0-r0",
    "arch": "aarch64",
    "size": "1234",
    "pkgdesc": "Alpha package",
    "url": "https://example.invalid/alpha",
    "license": "MIT",
    "origin": "alpha",
    "maintainer": "Astraloid <apk@astraloid.invalid>",
    "builddate": "1700000000",
}


class IndexTest(unittest.TestCase):
    def test_parse_apk_reports_index_fields_and_checksum(self):
        body, control = make_apk(ALPHA_FIELDS, depend=("fex-emu", "curl"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "alpha-1.0-r0.apk"
            path.write_bytes(body)
            record = apkrepo.parse_apk(path)
        expected_c = "Q1" + base64.b64encode(hashlib.sha1(control).digest()).decode(
            "ascii"
        )
        self.assertEqual(record["C"], expected_c)
        self.assertEqual(record["P"], "alpha")
        self.assertEqual(record["V"], "1.0-r0")
        self.assertEqual(record["A"], "aarch64")
        self.assertEqual(record["S"], str(len(body)))
        self.assertEqual(record["I"], "1234")
        self.assertEqual(record["T"], "Alpha package")
        self.assertEqual(record["U"], "https://example.invalid/alpha")
        self.assertEqual(record["L"], "MIT")
        self.assertEqual(record["o"], "alpha")
        self.assertEqual(record["m"], "Astraloid <apk@astraloid.invalid>")
        self.assertEqual(record["t"], "1700000000")
        self.assertEqual(record["D"], "fex-emu curl")

    def test_unsigned_apk_is_refused(self):
        body, _ = make_apk(ALPHA_FIELDS, signed=False)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "alpha.apk"
            path.write_bytes(body)
            with self.assertRaisesRegex(apkrepo.ResolveError, "unsigned"):
                apkrepo.parse_apk(path)

    def test_render_index_sorts_and_formats_records(self):
        records = [
            {"C": "Q1b", "P": "zeta", "V": "2.0-r0", "A": "aarch64", "S": "9"},
            {
                "C": "Q1a",
                "P": "alpha",
                "V": "1.0-r0",
                "A": "aarch64",
                "S": "8",
                "D": "fex-emu",
                "T": "",
            },
        ]
        text = apkrepo.render_index(records)
        self.assertEqual(
            text,
            "C:Q1a\nP:alpha\nV:1.0-r0\nA:aarch64\nS:8\nD:fex-emu\n\nC:Q1b\nP:zeta\nV:2.0-r0\nA:aarch64\nS:9\n\n",
        )

    def test_build_index_writes_description_and_signed_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk_dir = Path(tmp) / "apk"
            apk_dir.mkdir()
            alpha, _ = make_apk(ALPHA_FIELDS)
            zeta_fields = dict(ALPHA_FIELDS, pkgname="zeta", pkgver="2.0-r0")
            zeta, _ = make_apk(zeta_fields)
            (apk_dir / "alpha-1.0-r0.apk").write_bytes(alpha)
            (apk_dir / "zeta-2.0-r0.apk").write_bytes(zeta)
            privkey = Path(tmp) / "astraloid.rsa"
            pubkey = Path(tmp) / "astraloid.rsa.pub"
            privkey.write_text("private fixture\n")
            pubkey.write_text("public fixture\n")
            signer = Path(tmp) / "abuild-sign"
            log = Path(tmp) / "signer.args"
            signer.write_text(
                f'#!/bin/sh\nprintf "%s\\n" "$@" > "{log}"\nprintf "signed" >> "$5"\n'
            )
            signer.chmod(0o755)
            index_path = apkrepo.build_index(apk_dir, privkey, pubkey, str(signer))
            self.assertEqual(index_path, apk_dir / "APKINDEX.tar.gz")
            args = log.read_text().splitlines()
            self.assertEqual(args[0], "-k")
            self.assertEqual(args[1], str(privkey))
            self.assertEqual(args[2], "-p")
            self.assertEqual(args[3], str(pubkey))
            self.assertEqual(args[4], str(index_path))
            raw = index_path.read_bytes()
            self.assertTrue(raw.endswith(b"signed"))

    def test_build_index_refuses_missing_key_or_no_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk_dir = Path(tmp) / "apk"
            apk_dir.mkdir()
            alpha, _ = make_apk(ALPHA_FIELDS)
            (apk_dir / "alpha-1.0-r0.apk").write_bytes(alpha)
            pubkey = Path(tmp) / "pub"
            pubkey.write_text("public")
            with self.assertRaisesRegex(apkrepo.ResolveError, "signing key"):
                apkrepo.build_index(apk_dir, Path(tmp) / "missing", pubkey)
            self.assertFalse((apk_dir / "APKINDEX.tar.gz").exists())
            privkey = Path(tmp) / "priv"
            privkey.write_text("private")
            empty = Path(tmp) / "empty"
            empty.mkdir()
            with self.assertRaisesRegex(apkrepo.ResolveError, "no .apk"):
                apkrepo.build_index(empty, privkey, pubkey)

    def test_failed_signer_leaves_no_unsigned_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk_dir = Path(tmp) / "apk"
            apk_dir.mkdir()
            alpha, _ = make_apk(ALPHA_FIELDS)
            (apk_dir / "alpha-1.0-r0.apk").write_bytes(alpha)
            privkey = Path(tmp) / "priv"
            pubkey = Path(tmp) / "pub"
            privkey.write_text("private")
            pubkey.write_text("public")
            signer = Path(tmp) / "abuild-sign"
            signer.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
            signer.chmod(0o755)
            with self.assertRaisesRegex(apkrepo.ResolveError, "abuild-sign failed"):
                apkrepo.build_index(apk_dir, privkey, pubkey, str(signer))
            self.assertFalse((apk_dir / "APKINDEX.tar.gz").exists())

    def test_build_index_refuses_an_unsigned_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk_dir = Path(tmp) / "apk"
            apk_dir.mkdir()
            body, _ = make_apk(ALPHA_FIELDS, signed=False)
            (apk_dir / "alpha-1.0-r0.apk").write_bytes(body)
            privkey = Path(tmp) / "priv"
            pubkey = Path(tmp) / "pub"
            privkey.write_text("private")
            pubkey.write_text("public")
            with self.assertRaisesRegex(apkrepo.ResolveError, "unsigned"):
                apkrepo.build_index(apk_dir, privkey, pubkey, "true")
            self.assertFalse((apk_dir / "APKINDEX.tar.gz").exists())


class RecipeTest(unittest.TestCase):
    RECIPES = ("fex-emu", "steam-runtime-arm64", "steam")
    REPO_URL = "https://astralemu.github.io/lineage-linux/apk/aarch64/"

    def test_every_recipe_is_english_spdx_and_has_no_pinned_upstream(self):
        for pkg in self.RECIPES:
            text = (REPO_DIR / pkg / "APKBUILD").read_text()
            self.assertIn(
                "SPDX-License-Identifier: Apache-2.0", text.splitlines()[0], pkg
            )
            self.assertTrue(all(ord(char) < 128 for char in text), pkg)
            self.assertEqual(text.count(apkrepo.MARK_BEGIN), 1, pkg)
            self.assertEqual(text.count(apkrepo.MARK_END), 1, pkg)
            block = text.split(apkrepo.MARK_BEGIN)[1].split(apkrepo.MARK_END)[0]
            for line in block.splitlines():
                line = line.strip()
                if not line:
                    continue
                key, _, value = line.partition("=")
                self.assertEqual(value, "", f"{pkg} pins {key}")
            self.assertIn("What rolls", text, pkg)
            self.assertIn(self.REPO_URL, text, pkg)
            self.assertIn('arch="aarch64"', text, pkg)
            for banned in ("git clone", "|| true", 'sha512sums=""'):
                if banned == 'sha512sums=""' and pkg == "steam":
                    continue
                self.assertNotIn(banned, text, pkg)

    def test_fex_recipe_builds_the_steamrt4_depot(self):
        text = (REPO_DIR / "fex-emu" / "APKBUILD").read_text()
        for needle in (
            "-DBUILD_STEAM_SUPPORT=True",
            "-DBUILD_THUNKS=True",
            "-DENABLE_CLANG_THUNKS=True",
            "-DUSE_LINKER=lld",
            "-DBUILD_TESTING=False",
            "-DOVERRIDE_VERSION=",
            "-DOVERRIDE_HASH=",
            "sudo chroot",
            "steamrt4-sdk-sysroot.tar.gz",
            "submodules.map",
            "/usr/share/steam/compatibilitytools.d/fex-emu",
            "FEXCompatTool",
            "emulator.json",
            'depends="steam-runtime-arm64"',
        ):
            self.assertIn(needle, text)

    def test_runtime_recipe_installs_unmodified_compatibility_tool(self):
        text = (REPO_DIR / "steam-runtime-arm64" / "APKBUILD").read_text()
        for needle in (
            "/usr/share/steam/compatibilitytools.d/SteamLinuxRuntime_4-arm64",
            "SteamLinuxRuntime_4-arm64.tar.xz",
            "steamrt4_platform_*/files",
            "/usr/lib/aarch64-linux-gnu",
            "ld-linux-aarch64.so.1",
            "libstdc++.so.6",
            "!strip",
        ):
            self.assertIn(needle, text)
        post = (
            REPO_DIR / "steam-runtime-arm64" / "steam-runtime-arm64.post-install"
        ).read_text()
        self.assertIn("/lib/ld-linux-aarch64.so.1", post)
        self.assertIn("/usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1", post)

    def test_runtime_package_symlinks_point_inside_the_packaged_runtime(self):
        libs = (
            "ld-linux-aarch64.so.1",
            "libc.so.6",
            "libm.so.6",
            "libpthread.so.0",
            "libdl.so.2",
            "librt.so.1",
            "libgcc_s.so.1",
        )
        versioned = "libstdc++.so.6.0.33"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            srcdir = work / "src"
            src = srcdir / "SteamLinuxRuntime_4-arm64"
            platform = (
                src
                / "steamrt4_platform_4.0.20261209.273066"
                / "files"
                / "lib"
                / "aarch64-linux-gnu"
            )
            platform.mkdir(parents=True)
            (src / "run").write_text("#!/bin/sh\n")
            (src / "toolmanifest.vdf").write_text('"manifest" {}\n')
            for lib in libs:
                (platform / lib).write_text("library\n")
            (platform / versioned).write_text("library\n")
            pkgdir = work / "pkg"
            env = dict(os.environ)
            env.update(
                srcdir=str(srcdir),
                pkgdir=str(pkgdir),
                APKBUILD=str(REPO_DIR / "steam-runtime-arm64" / "APKBUILD"),
            )
            result = subprocess.run(
                ["/bin/sh", "-c", '. "$APKBUILD"\npackage\n'],
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            links = pkgdir / "usr" / "lib" / "aarch64-linux-gnu"
            expected = {**{lib: lib for lib in libs}, "libstdc++.so.6": versioned}
            for name, actual in expected.items():
                link = links / name
                self.assertTrue(link.is_symlink(), f"{name} was not created")
                target = os.path.normpath(
                    os.path.join(str(link.parent), os.readlink(link))
                )
                packaged = (
                    pkgdir
                    / "usr"
                    / "share"
                    / "steam"
                    / "compatibilitytools.d"
                    / "SteamLinuxRuntime_4-arm64"
                    / platform.relative_to(src)
                    / actual
                )
                self.assertEqual(target, str(packaged), name)
                self.assertTrue(link.exists(), f"{name} is a dangling symlink")

    def test_fex_recipe_builds_with_clang_in_the_sysroot(self):
        # The SteamRT4 SDK sysroot ships cc and c++ pointing at GCC (the Debian
        # default), and FEX refuses to configure with GCC (CMakeLists.txt: FEX
        # only builds with Clang). The chroot command must select clang itself:
        # env -i drops any inherited CC/CXX and the recipe's apt-get list must
        # install clang like the upstream SteamRT4 CI job does.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            srcdir = work / "src"
            root = srcdir / "steamrt4-root"
            (root / "etc" / "apt").mkdir(parents=True)
            (root / "etc" / "apt" / "sources.list").write_text("deb x\n")
            builddir = srcdir / "FEX-FEX-2612.1"
            builddir.mkdir(parents=True)
            (builddir / "LICENSE").write_text("MIT\n")
            fakebin = work / "bin"
            fakebin.mkdir()
            log = work / "sudo.log"
            sudo = fakebin / "sudo"
            sudo.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$@" >> "$SUDO_LOG"\n'
                'if [ "$1" = chroot ]; then mkdir -p "$2/fex/install"; fi\n'
            )
            sudo.chmod(0o755)
            pkgdir = work / "pkg"
            env = dict(os.environ)
            env.update(
                PATH=f"{fakebin}:{env['PATH']}",
                SUDO_LOG=str(log),
                srcdir=str(srcdir),
                pkgdir=str(pkgdir),
                pkgver="2612.1",
                _fecommit="b" * 40,
                APKBUILD=str(REPO_DIR / "fex-emu" / "APKBUILD"),
            )
            result = subprocess.run(
                [
                    "/bin/sh",
                    "-c",
                    (
                        '. "$APKBUILD"\n'
                        "pkgver=2612.1\n_fecommit=bbbb\n"
                        'builddir="$srcdir/FEX-FEX-$pkgver"\nbuild\n'
                    ),
                ],
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            raw = log.read_text()
            args = raw.splitlines()
            self.assertIn("chroot", args)
            self.assertIn("CC=clang", args)
            self.assertIn("CXX=clang++", args)
            self.assertRegex(
                raw, r"apt-get install -y --no-install-recommends clang lld "
            )

    def test_steam_recipe_matches_hashes_and_does_not_ship_the_client(self):
        text = (REPO_DIR / "steam" / "APKBUILD").read_text()
        listed = text.split('sha512sums="', 1)[1].split('"', 1)[0].splitlines()
        sums = {}
        for line in listed:
            line = line.strip()
            if line:
                digest, name = line.split("  ", 1)
                sums[name] = digest
        self.assertEqual(set(sums), {"steam.sh", "steam.desktop"})
        self.assertNotIn("steam.post-install", text.split("sha512sums=", 1)[0])
        self.assertTrue((REPO_DIR / "steam" / "steam.post-install").is_file())
        for name, digest in sums.items():
            self.assertEqual(
                sha512((REPO_DIR / "steam" / name).read_bytes()), digest, name
            )
        self.assertIn('depends="fex-emu steam-runtime-arm64', text)
        self.assertIn('install="$pkgname.post-install"', text)
        for item in (REPO_DIR / "steam").iterdir():
            self.assertNotIn(
                item.suffix, (".apk", ".deb", ".xz", ".tar", ".gz"), item.name
            )
        wrapper = (REPO_DIR / "steam" / "steam.sh").read_text()
        for needle in (
            "FEXBash",
            "FEX_ROOTFS=",
            "FEX_THUNKHOSTLIBS=",
            "FEX_THUNKGUESTLIBS=",
            "STEAMOS=1",
            "/usr/lib/steam/valve/bin_steam.sh",
            "Steam Subscriber Agreement",
            self.REPO_URL,
        ):
            self.assertIn(needle, wrapper)
        post = (REPO_DIR / "steam" / "steam.post-install").read_text()
        for needle in (
            "https://repo.steampowered.com/steam/archive/stable/steam_latest.deb",
            "SHA256SUMS",
            "sha256sum -c",
            self.REPO_URL,
        ):
            self.assertIn(needle, post)
        desktop = (REPO_DIR / "steam" / "steam.desktop").read_text()
        self.assertIn("Exec=/usr/bin/steam", desktop)

    def test_scripts_parse_and_are_english(self):
        scripts = [
            REPO_DIR / "build.sh",
            REPO_DIR / "steam" / "steam.sh",
            REPO_DIR / "steam" / "steam.post-install",
            REPO_DIR / "steam-runtime-arm64" / "steam-runtime-arm64.post-install",
            REPO_DIR / "steam-runtime-arm64" / "steam-runtime-arm64.pre-deinstall",
        ]
        for script in scripts:
            data = script.read_text()
            self.assertIn("SPDX-License-Identifier: Apache-2.0", data, script.name)
            self.assertTrue(all(ord(char) < 128 for char in data), script.name)
            result = subprocess.run(
                ["/bin/sh", "-n", str(script)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")
        build = (REPO_DIR / "build.sh").read_text()
        for needle in (
            "alpine-sdk",
            "abuild -q",
            "apkrepo.py resolve",
            "apkrepo.py index",
            "apk verify",
            "APKINDEX.tar.gz",
            "astraloid.rsa.pub",
            "site/apk/aarch64",
            "refusing to build an unsigned repository",
        ):
            self.assertIn(needle, build)
        self.assertNotIn("|| true", build)


class WorkflowTest(unittest.TestCase):
    WORKFLOW = (ROOT / ".github" / "workflows" / "apk-repo.yml").read_text()

    def job(self, name):
        match = re.search(
            rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z_]+:\n|\Z)",
            self.WORKFLOW,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(match, f"job {name} is missing")
        return match.group(1)

    def test_triggers_are_weekly_push_and_manual_only(self):
        self.assertNotIn("pull_request", self.WORKFLOW)
        on_block = self.WORKFLOW.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertIn("schedule:", on_block)
        self.assertIn("push:", on_block)
        self.assertIn("workflow_dispatch:", on_block)
        cron = re.search(r"cron:\s*'([^']+)'", on_block)
        self.assertIsNotNone(cron)
        fields = cron.group(1).split()
        self.assertEqual(len(fields), 5)
        self.assertRegex(fields[4], r"^(\*|([0-7](-[0-7])?(,[0-7])*))$")

    def test_permissions_are_minimal(self):
        self.assertIn("\npermissions:\n  contents: read\n", self.WORKFLOW)
        self.assertNotIn("write-all", self.WORKFLOW)
        self.assertNotIn("contents: write", self.WORKFLOW)
        build = self.job("build")
        self.assertNotIn("pages: write", build)
        deploy = self.job("deploy")
        self.assertIn("pages: write", deploy)
        self.assertIn("id-token: write", deploy)
        self.assertIn("name: github-pages", deploy)
        self.assertIn("actions/deploy-pages@", deploy)
        self.assertIn("needs: build", deploy)
        self.assertIn("github.event.repository.default_branch", deploy)

    def test_signing_secrets_are_required(self):
        build = self.job("build")
        self.assertIn("secrets.APK_SIGNING_KEY", build)
        self.assertIn("secrets.APK_SIGNING_PUB", build)
        self.assertIn("refusing to build an unsigned repository", build)
        self.assertIn("exit 1", build)
        self.assertIn("/etc/apk/keys", (REPO_DIR / "build.sh").read_text())
        self.assertIn("apk verify", build + (REPO_DIR / "build.sh").read_text())

    def test_pages_deployment_uses_the_apk_url(self):
        self.assertIn("https://astralemu.github.io/lineage-linux/apk/", self.WORKFLOW)
        build = self.job("build")
        self.assertIn("actions/upload-pages-artifact@", build)
        self.assertIn("apkrepo-out/site", build)
        self.assertIn("persist-credentials: false", build)
        self.assertIn("ubuntu-24.04-arm", build)
        self.assertIn("apk-repo/build.sh", build)
        self.assertIn("docker run", build)
        self.assertIn(":ro", build)

    def test_every_tracked_text_file_is_english(self):
        files = list((REPO_DIR).rglob("*")) + [
            ROOT / ".github" / "workflows" / "apk-repo.yml"
        ]
        for path in files:
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            data = path.read_text()
            self.assertTrue(all(ord(char) < 128 for char in data), path.name)


if __name__ == "__main__":
    unittest.main()
