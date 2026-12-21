# SPDX-License-Identifier: Apache-2.0
"""The apps module: the declaration, the resolution and checks of each app, the
generated Soong files, and the integrate and use_linux_android runs for it."""

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import apps_module as apps
import integrate
import module_registry
import use_linux_android

LICENSE = b"license text\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


def apk(package, members=()):
    """An APK whose manifest names package; members are (name, compression)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        manifest = package.encode("utf-16-le")
        archive.writestr("AndroidManifest.xml", manifest, zipfile.ZIP_DEFLATED)
        for name, compression in members:
            archive.writestr(name, b"x" * 8, compression)
    return buffer.getvalue()


ONE = apk("org.example.one")
TWO = apk("org.example.two", [("lib/arm64-v8a/liba.so", zipfile.ZIP_DEFLATED)])


def entry_one(**extra):
    return {
        "name": "One",
        "package": "org.example.one",
        "license": "GPL-3.0",
        "github": "owner/one",
        "asset": "one-{tag}-{abi}.apk",
        "permissions": ["android.permission.POST_NOTIFICATIONS"],
        **extra,
    }


def entry_two(**extra):
    return {
        "name": "org.example.two",
        "package": "org.example.two",
        "license": "Apache-2.0",
        "url": "https://example.org/two.apk",
        "sha256": sha(TWO),
        "license_url": "https://example.org/LICENSE",
        "license_sha256": sha(LICENSE),
        "privileged": True,
        "privapp_permissions": ["android.permission.WRITE_SECURE_SETTINGS"],
        **extra,
    }


class Upstream:
    """The answers of the fake upstream, by URL; counts what was asked."""

    def __init__(self, digest=None, spdx="GPL-3.0", sha1=None):
        api = "https://api.github.com/repos/owner/one"
        asset = {
            "name": "one-v1-arm64-v8a.apk",
            "digest": f"sha256:{sha(ONE)}" if digest is None else digest,
            "browser_download_url": "https://example.org/one.apk",
        }
        self.release = {"tag_name": "v1", "assets": [asset]}
        self.license = {
            "license": {"spdx_id": spdx},
            "download_url": "https://example.org/one-license",
            "sha": sha1 or blob(LICENSE),
        }
        self.pages = {
            f"{api}/releases/latest": lambda: json.dumps(self.release).encode(),
            f"{api}/license?ref=v1": lambda: json.dumps(self.license).encode(),
            "https://example.org/one.apk": lambda: ONE,
            "https://example.org/one-license": lambda: LICENSE,
            "https://example.org/two.apk": lambda: TWO,
            "https://example.org/LICENSE": lambda: LICENSE,
        }
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        return self.pages[url]()


class Temp(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.dest = self.tmp / "apps"


class DeclarationTest(Temp):
    def test_refused_declarations(self):
        no_url = entry_one()
        del no_url["github"]
        cases = [
            ("{", "not JSON"),
            ("[]", "non-empty JSON array"),
            ("{}", "non-empty JSON array"),
            ([1], "not an object"),
            ([entry_one(name="../x")], "name"),
            ([entry_one(url="https://a")], "exactly one of"),
            ([no_url], "exactly one of"),
            ([entry_one(extra=1)], "unknown ['extra']"),
            ([entry_one(package="nodots")], "package"),
            ([entry_one(license=3)], "license"),
            ([entry_one(github="a/../b")], "github"),
            ([entry_one(asset="a/b")], "asset"),
            ([entry_two(url="http://a")], "not an HTTPS URL"),
            ([entry_two(license_sha256="00")], "license_sha256"),
            ([entry_one(sha256="zz")], "sha256"),
            ([entry_one(privileged="yes")], "true or false"),
            ([entry_one(permissions="a.b")], "must be a list"),
            ([entry_one(permissions=['a.b"/>'])], "permissions"),
            ([entry_two(privileged=False)], "needs privileged"),
            ([entry_one(), entry_one(package="a.b")], "name is declared twice"),
            ([entry_one(), entry_one(name="B")], "package is declared twice"),
        ]
        for value, message in cases:
            text = value if isinstance(value, str) else json.dumps(value)
            with self.subTest(message=message):
                with self.assertRaises(apps.AppsError) as caught:
                    apps.parse(text)
                self.assertIn(message, str(caught.exception))


class ApplyTest(Temp):
    def apply(self, entries, upstream=None, abi="arm64-v8a"):
        text = json.dumps(entries) if entries else ""
        return apps.apply(self.dest, text, abi, upstream or Upstream())

    def refused(self, message, entries, upstream=None, abi="arm64-v8a"):
        with self.assertRaises(apps.AppsError) as caught:
            self.apply(entries, upstream, abi)
        self.assertIn(message, str(caught.exception))

    def read(self, name):
        return (self.dest / name).read_text(encoding="utf-8")

    def test_each_app_is_independent_and_verified(self):
        self.assertEqual(self.apply([entry_one()]), ["One"])
        self.assertNotIn("org.example.two", self.read("product.mk"))
        self.assertEqual(self.apply([entry_two()]), ["org.example.two"])
        self.assertNotIn("One", self.read("product.mk"))
        self.assertFalse((self.dest / "One.apk").exists())
        self.assertFalse((self.dest / "default-permissions-One.xml").exists())
        self.assertEqual(apps.verify(self.dest), [])

    def test_generated_files(self):
        self.apply([entry_one(), entry_two()])
        blueprint = self.read("Android.bp")
        self.assertEqual(blueprint.count("android_app_import {"), 2)
        self.assertEqual(blueprint.count("skip_preprocessed_apk_checks"), 1)
        self.assertEqual(blueprint.count("    privileged: true"), 1)
        self.assertIn('fixed="false"', self.read("default-permissions-One.xml"))
        self.assertIn(
            '<privapp-permissions package="org.example.two">',
            self.read("privapp-permissions-org.example.two.xml"),
        )
        self.assertIn("tree/v1", self.read("One-NOTICE.txt"))
        self.assertEqual(
            apps.installed_paths(self.dest),
            [
                "product/app/One/One.apk",
                "product/priv-app/org.example.two/org.example.two.apk",
            ],
        )

    def test_rerun_keeps_the_list_and_the_downloaded_apk(self):
        self.apply([entry_one()])
        upstream = Upstream()
        self.assertEqual(self.apply(None, upstream), ["One"])
        self.assertNotIn("https://example.org/one.apk", upstream.asked)

    def test_digest_license_and_asset_checks(self):
        self.refused("needs the abi option", [entry_one()], abi="")
        self.refused("0 assets", [entry_one()], abi="x86")
        self.refused("not the declared", [entry_one(sha256="0" * 64)], Upstream())
        self.refused("declare sha256", [entry_one()], Upstream(digest=""))
        self.refused("SHA-256 is", [entry_one()], Upstream(digest="sha256:" + "0" * 64))
        self.refused("license is MIT", [entry_one()], Upstream(spdx="MIT"))
        self.refused("blob hash", [entry_one()], Upstream(sha1="0" * 40))
        self.refused("SHA-256 is", [entry_two(license_sha256="0" * 64)])
        self.refused("SHA-256 is", [entry_two(sha256="0" * 64)])
        self.assertEqual(
            self.apply([entry_one(sha256=sha(ONE))], Upstream(digest="")), ["One"]
        )

    def test_abi_option(self):
        # With an abi the pattern substitutes it before matching: an upstream
        # publishing an x86 asset is found with abi="x86".
        upstream = Upstream()
        upstream.release["assets"][0]["name"] = "one-v1-x86.apk"
        self.assertEqual(self.apply([entry_one()], upstream, abi="x86"), ["One"])
        # A pattern without {abi} matches whatever the abi is: one universal APK.
        universal = Upstream()
        universal.release["assets"][0]["name"] = "one-v1.apk"
        entry = entry_one(asset="one-{tag}.apk")
        self.assertEqual(self.apply([entry], universal), ["One"])

    def test_unreadable_answers(self):
        for body, message in ((b"<", "unreadable API"), (b"[]", "unexpected API")):
            upstream = Upstream()
            for url in list(upstream.pages):
                upstream.pages[url] = lambda body=body: body
            self.refused(message, [entry_one()], upstream)

    def test_no_declaration(self):
        self.refused("no app declared", None)
        self.assertIn("missing", apps.verify(self.dest)[0])
        self.assertEqual(apps.installed_paths(self.dest), [])

    def test_apk_checks(self):
        self.refused("not in the APK manifest", [entry_one(package="a.b")])
        upstream = Upstream(digest=f"sha256:{sha(b'junk')}")
        upstream.pages["https://example.org/one.apk"] = lambda: b"junk"
        self.refused("not a usable APK", [entry_one()], upstream)

    def test_preprocessed_issues(self):
        stored, packed = zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED
        path = self.tmp / "a.apk"
        for members, privileged, expected in (
            ([("classes.dex", packed)], False, False),
            ([("classes.dex", packed)], True, True),
            ([("res.bin", stored)], False, True),
        ):
            path.write_bytes(apk("org.example.one", members))
            declared = entry_one(privileged=privileged)
            self.assertEqual(apps.inspect_apk(path, declared), expected, members)

    def test_verify_reports_changes(self):
        self.apply([entry_one()])
        other = json.dumps([entry_two()])
        self.assertIn("not the declared apps", apps.verify(self.dest, other)[0])
        (self.dest / "product.mk").write_text("", encoding="utf-8")
        (self.dest / "One.apk").write_bytes(b"changed")
        (self.dest / "One-LICENSE.txt").unlink()
        self.assertEqual(len(apps.verify(self.dest)), 3)

    def test_broken_lock(self):
        self.dest.mkdir()
        (self.dest / apps.LOCK).write_text("{}", encoding="utf-8")
        with self.assertRaises(apps.AppsError):
            apps.read_lock(self.dest)

    def test_default_download_uses_the_job_token(self):
        upstream = Upstream()
        with (
            mock.patch.object(apps, "fetch", lambda url, token: upstream(url)),
            mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t"}),
        ):
            self.assertEqual(
                apps.apply(self.dest, json.dumps([entry_two()]), ""),
                ["org.example.two"],
            )


class FetchTest(unittest.TestCase):
    def answer(self, url):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = url
        response.read.return_value = b"body"
        return response

    def test_token_only_goes_to_the_api(self):
        for url, sent in (
            ("https://api.github.com/repos/a/b", True),
            ("https://example.org/a", False),
        ):
            with mock.patch("urllib.request.urlopen") as urlopen:
                urlopen.return_value = self.answer(url)
                self.assertEqual(apps.fetch(url, "secret"), b"body")
            request = urlopen.call_args[0][0]
            self.assertEqual(request.has_header("Authorization"), sent)

    def test_refused_downloads(self):
        with self.assertRaises(apps.AppsError):
            apps.fetch("http://example.org")
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value = self.answer("http://example.org")
            with self.assertRaises(apps.AppsError):
                apps.fetch("https://example.org")
            urlopen.side_effect = OSError("down")
            with self.assertRaises(apps.AppsError):
                apps.fetch("https://example.org")


class IntegrateTest(Temp):
    """The module of the committed contract, applied to a fake synced tree."""

    def setUp(self):
        super().setUp()
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfig.mk").write_text(
            "TARGET_CPU_ABI := arm64-v8a\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
        patcher = mock.patch.object(apps, "fetch", lambda url, token: Upstream()(url))
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_tool(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = integrate.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_apply_verify_and_check_output(self):
        tree, out = str(self.tree), self.tmp / "out"
        out.mkdir()
        check = ("check-output", str(out), "--tree", tree, "--module", "apps")
        code, text = self.run_tool(*check)
        self.assertEqual(code, 1)
        self.assertIn("no app applied", text)
        declared = json.dumps([entry_one()])
        code, text = self.run_tool(
            "apply", tree, "--module", "apps", "--apps", declared
        )
        self.assertEqual(code, 0, text)
        self.assertIn("One", text)
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertEqual(code, 0, text)
        code, text = self.run_tool(*check)
        self.assertIn("One.apk: missing from the build", text)
        (self.tree / "vendor/extra/apps/One.apk").unlink()
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertEqual(code, 1)
        (self.tree / "vendor/extra/apps/apps.lock.json").write_text("{", "utf-8")
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertIn("unreadable lock", text)
        code, text = self.run_tool("apply", tree, "--module", "apps")
        self.assertEqual(code, 2)

    def test_apps_only_for_the_generator(self):
        code, text = self.run_tool(
            "apply", str(self.tree), "--module", "defaults", "--apps", "[]"
        )
        self.assertEqual(code, 2)
        self.assertIn("takes no apps", text)

    def test_abi(self):
        self.assertEqual(integrate.target_abi(self.tree, "x86_64"), "x86_64")
        self.assertEqual(integrate.target_abi(self.tree, "auto"), "arm64-v8a")
        self.assertEqual(integrate.target_abi(self.tmp / "none", "auto"), "")

    def test_use_linux_android_passes_the_apps(self):
        declared = json.dumps([entry_one()])
        ran = []
        with (
            mock.patch.object(
                use_linux_android.Runner,
                "run",
                lambda self, args, **kwargs: ran.append(args),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = use_linux_android.main(
                [
                    "--tree",
                    str(self.tree),
                    "--stack",
                    str(ROOT),
                    "--module",
                    "apps",
                    "--no-sync",
                    "--apps",
                    declared,
                ]
            )
        self.assertEqual(code, 0)
        commands = {args[2]: args for args in ran if "integrate.py" in args[1]}
        self.assertEqual(commands["apply"][-2:], ["--apps", declared])
        self.assertNotIn("--apps", commands["verify"])

    def test_container_forwards_the_token_by_name(self):
        runner = use_linux_android.Runner("podman", "image", self.tree, ROOT)
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "secret"}):
            argv, _ = runner.command(["python3"])
        self.assertIn("GITHUB_TOKEN", argv)
        self.assertNotIn("secret", " ".join(argv))


class RegistryTest(Temp):
    def test_generator_needs_the_abi_option(self):
        shutil.copytree(ROOT / "modules", self.tmp / "modules")
        contract = json.loads(
            (ROOT / "contract/interfaces.json").read_text(encoding="utf-8")
        )
        entry = next(m for m in contract["modules"] if m["name"] == "apps")
        entry["generator"] = "other"
        with self.assertRaises(module_registry.ModuleError):
            module_registry.validate(contract, self.tmp, "c")
