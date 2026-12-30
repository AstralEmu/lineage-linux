# SPDX-License-Identifier: Apache-2.0
"""The apps module: the store declaration (the export URLs, the additional
apps, the optional Shizuku), the resolution and checks of every redistriburated
app, the generated Soong files, the neverallow patch, the device-side merge of
the store service, and the integrate and use_linux_android runs for it."""

import contextlib
import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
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
SHIZUKU_LICENSE = b"Apache 2.0 text\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(
        b"blob %d\0" % len(data) + data, usedforsecurity=False
    ).hexdigest()


def apk(package, members=()):
    """An APK whose manifest names package; members are (name, compression),
    with the arm64 and x86 libraries of the Shizuku APK by default."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        manifest = package.encode("utf-16-le")
        archive.writestr("AndroidManifest.xml", manifest, zipfile.ZIP_DEFLATED)
        libs = [
            ("lib/arm64-v8a/libadb.so", zipfile.ZIP_STORED),
            ("lib/arm64-v8a/librish.so", zipfile.ZIP_STORED),
            ("lib/arm64-v8a/libshizuku.so", zipfile.ZIP_STORED),
            ("lib/x86/libother.so", zipfile.ZIP_STORED),
        ]
        for name, compression in members or libs:
            archive.writestr(name, b"x" * 8, compression)
    return buffer.getvalue()


OBTAINIUM_APK = apk("dev.imranr.obtainium")
ONE_BYTES = b"apk bytes"
SHIZUKU_APK = apk(
    "moe.shizuku.privileged.api",
    [
        ("classes.dex", zipfile.ZIP_DEFLATED),
        ("lib/arm64-v8a/libadb.so", zipfile.ZIP_STORED),
        ("lib/arm64-v8a/librish.so", zipfile.ZIP_STORED),
        ("lib/arm64-v8a/libshizuku.so", zipfile.ZIP_STORED),
        ("lib/x86/libother.so", zipfile.ZIP_STORED),
    ],
)


def entry(**extra):
    """One additional entry of the caller's list; a None source is absent."""
    value = {
        "package": "com.nendo.argosy",
        "name": "Argosy",
        "github": "rommapp/argosy-launcher",
        "category": "Frontend",
        **extra,
    }
    return {key: item for key, item in value.items() if item is not None}


def entry_url(**extra):
    return entry(github=None, url="https://example.net/argosy/", **extra)


def decl(sources=None, entries=None, shizuku=False, **extra):
    value = {
        "sources": sources if sources is not None else [],
        "apps": entries if entries is not None else [],
        "shizuku": shizuku,
    }
    value.update(extra)
    return json.dumps(value)


def test_data_excerpt() -> str:
    """The exact upstream lines 510-515 the test-data hunk of the patch sits on."""
    nl = chr(10)
    return (
        nl.join(
            [
                "/system/bin/bert_collector".ljust(66) + "bert_collector_exec",
                "/system/bin/omapi".ljust(66) + "omapi_exec",
                "/system/bin/casefolding_remover".ljust(66)
                + "casefolding_remover_exec",
                "",
                "/vendor".ljust(66) + "vendor_file",
                "/vendor/does_not_exist".ljust(66) + "vendor_file",
            ]
        )
        + nl
    )


class Upstream:
    """The answers of the fake upstream for the redistriburated apps."""

    def __init__(self, obtainium=True, shizuku=True):
        api = "https://api.github.com/repos"
        self.pages = {}
        if obtainium:
            self.pages.update(
                {
                    f"{api}/ImranR98/Obtainium/releases/latest": lambda: json.dumps(
                        {
                            "tag_name": "v2",
                            "assets": [
                                {
                                    "name": "app-arm64-v8a-release.apk",
                                    "digest": f"sha256:{sha(OBTAINIUM_APK)}",
                                    "browser_download_url": "https://example.org/obtainium.apk",
                                }
                            ],
                        }
                    ).encode(),
                    f"{api}/ImranR98/Obtainium/license?ref=v2": lambda: json.dumps(
                        {
                            "license": {"spdx_id": "GPL-3.0"},
                            "download_url": "https://example.org/obtainium-license",
                            "sha": blob(LICENSE),
                        }
                    ).encode(),
                    "https://example.org/obtainium.apk": lambda: OBTAINIUM_APK,
                    "https://example.org/obtainium-license": lambda: LICENSE,
                }
            )
        if shizuku:
            self.pages.update(
                {
                    f"{api}/thedjchi/Shizuku/releases/latest": lambda: json.dumps(
                        {
                            "tag_name": "v13",
                            "assets": [
                                {
                                    "name": "shizuku-v13.apk",
                                    "digest": f"sha256:{sha(SHIZUKU_APK)}",
                                    "browser_download_url": "https://example.org/shizuku.apk",
                                }
                            ],
                        }
                    ).encode(),
                    f"{api}/thedjchi/Shizuku/license?ref=v13": lambda: json.dumps(
                        {
                            "license": {"spdx_id": "Apache-2.0"},
                            "download_url": "https://example.org/shizuku-license",
                            "sha": blob(SHIZUKU_LICENSE),
                        }
                    ).encode(),
                    "https://example.org/shizuku.apk": lambda: SHIZUKU_APK,
                    "https://example.org/shizuku-license": lambda: SHIZUKU_LICENSE,
                }
            )
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        page = self.pages.get(url)
        if page is None:
            return b"0"
        return page()


class Temp(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.dest = self.tmp / "apps"


class DeclarationTest(Temp):
    """The store declaration: the object, its URLs and its entries."""

    def refused(self, value, message, where=None):
        text = value if isinstance(value, str) else json.dumps(value)
        with self.assertRaises(apps.AppsError) as caught:
            apps.parse(text)
        self.assertIn(message, str(caught.exception))

    def test_refused_declarations(self):
        for value, message in (
            ("{", "not JSON"),
            ("[]", "an object with sources, apps and shizuku"),
            ("3", "an object with sources, apps and shizuku"),
            ('{"sources": [1]}', "a source is a URL or an object of url and sha256"),
            ('{"sources": "https://a"}', "must be a list"),
            ('{"sources": ["http://a"]}', "not an HTTPS URL"),
            (
                '{"sources": [' + json.dumps("https://u:p@example.org/a") + "]}",
                "credentials",
            ),
            ('{"sources": ["https://a/?token=x"]}', "credentials"),
            ('{"sources": ["https://a/?secret=x"]}', "credentials"),
            ('{"sources": ["https://a/?apiKey=x"]}', "credentials"),
            ('{"sources": ["https://a", "https://a"]}', "twice"),
            (decl(sources=[f"https://e/{i}" for i in range(33)]), "more than 32"),
            ('{"apps": [1]}', "an app is not an object"),
            ('{"apps": [{"name": "A", "github": "o/r"}]}', "package"),
            ({"apps": [entry(name="a b")]}, "name"),
            ({"apps": [entry(package="nodots")]}, "package"),
            (
                {
                    "apps": [
                        {
                            "package": "a.b",
                            "name": "A",
                            "github": "o/r",
                            "url": "https://x/",
                        }
                    ],
                    "shizuku": False,
                },
                "exactly one of",
            ),
            ({"apps": [{**entry(), "asset": "a.apk"}]}, "unknown"),
            ({"apps": [entry(category="a b")]}, "category"),
            (
                {
                    "apps": [
                        entry(
                            package="dev.imranr.obtainium",
                            github=None,
                            url="https://x/",
                        )
                    ],
                    "shizuku": False,
                },
                "reserved",
            ),
            (
                {
                    "apps": [
                        entry(
                            package="moe.shizuku.privileged.api",
                            github=None,
                            url="https://x/",
                        )
                    ],
                    "shizuku": False,
                },
                "reserved",
            ),
            (
                {"apps": [entry(), entry(name="B")], "shizuku": False},
                "package is declared twice",
            ),
            (
                {
                    "apps": [{"package": "a.b", "name": "A", "github": "o/../r"}],
                    "shizuku": False,
                },
                "github",
            ),
            (
                {
                    "apps": [{"package": "a.b", "name": "A", "url": "http://x/"}],
                    "shizuku": False,
                },
                "not an HTTPS URL",
            ),
            (decl(shizuku="yes"), "shizuku must be true or false"),
            (decl()[:-1] + ', "other": 1}', "unknown"),
        ):
            with self.subTest(message=message):
                self.refused(value, message)

    def test_a_url_is_pinned_or_bare_and_each_entry_carries_its_category(self):
        value = json.loads(
            decl(
                sources=[
                    "https://e.test/a.json",
                    {"url": "https://e.test/b.json", "sha256": "0" * 64},
                ],
                entries=[entry_url()],
            )
        )
        parsed = apps.parse(decl(sources=value["sources"], entries=value["apps"]))
        self.assertEqual(parsed["shizuku"], False)
        self.assertEqual(parsed["sources"][0], "https://e.test/a.json")
        self.assertEqual(
            parsed["sources"][1], {"url": "https://e.test/b.json", "sha256": "0" * 64}
        )
        self.assertEqual(apps.list_entry(parsed["apps"][0])["categories"], ["Frontend"])

    def test_defaults(self):
        self.assertEqual(
            apps.parse("{}"), {"sources": [], "apps": [], "shizuku": False}
        )


class ApplyTest(Temp):
    def apply(self, text, upstream=None, abi="arm64-v8a"):
        return apps.apply(
            self.dest, text if text is not None else "", abi, upstream or Upstream()
        )

    def refused(self, message, text, upstream=None, abi="arm64-v8a"):
        with self.assertRaises(apps.AppsError) as caught:
            self.apply(text, upstream, abi)
        self.assertIn(message, str(caught.exception))

    def read(self, name):
        return (self.dest / name).read_text(encoding="utf-8")

    def lock(self):
        return json.loads(self.read(apps.LOCK))

    def test_the_lock_records_the_resolved_abi_and_the_rerun_reuses_it(self):
        self.assertEqual(self.apply(decl()), ["Obtainium"])
        lock = json.loads((self.dest / apps.LOCK).read_text(encoding="utf-8"))
        self.assertEqual(lock.get("abi"), "arm64-v8a")
        self.assertEqual(apps.recorded_abi(self.dest), "arm64-v8a")
        # A rerun without a declaration keeps the store and the record.
        self.assertEqual(self.apply(None), ["Obtainium"])
        self.assertEqual(apps.recorded_abi(self.dest), "arm64-v8a")

    def test_the_store_is_always_obtainium(self):
        self.assertEqual(self.apply(decl()), ["Obtainium"])
        self.assertIn("android_app_import {", self.read("Android.bp"))
        self.assertEqual(self.lock()["shizuku"], False)
        self.assertEqual(self.lock()["sources"], [])
        self.assertEqual(
            apps.installed_paths(self.dest), ["product/app/Obtainium/Obtainium.apk"]
        )
        self.assertEqual(apps.verify(self.dest), [])

    def test_shizuku_is_optional_and_absent_when_off(self):
        self.apply(decl(shizuku=False))
        blueprint = self.read("Android.bp")
        self.assertNotIn("moe.shizuku", blueprint)
        self.assertNotIn("moe.shizuku", self.read("product.mk"))
        self.assertFalse((self.dest / "Shizuku.apk").exists())
        self.assertFalse((self.dest / "shizuku-libs" / "libadb.so").exists())
        self.assertFalse((self.dest / "default-permissions-shizuku.xml").exists())

    def test_shizuku_on_installs_the_integration(self):
        self.apply(decl(shizuku=True))
        blueprint = self.read("Android.bp")
        fragment = self.read("product.mk")
        self.assertTrue((self.dest / "Shizuku.apk").is_file())
        for lib in ("libadb", "librish", "libshizuku"):
            self.assertTrue((self.dest / "shizuku-libs" / f"{lib}.so").is_file())
            self.assertNotIn("libother", blueprint)
        self.assertIn('name: "moe.shizuku.privileged.api"', blueprint)
        self.assertIn("skip_preprocessed_apk_checks: true", blueprint)
        self.assertIn("cc_prebuilt_library_shared", blueprint)
        self.assertIn("shizuku-server", fragment)
        self.assertIn("default-permissions-shizuku", fragment)
        grants = self.read("default-permissions-shizuku.xml")
        self.assertIn("moe.shizuku.manager.permission.API_V23", grants)
        self.assertIn("dev.imranr.obtainium", grants)
        self.assertIn('fixed="false"', grants)
        self.assertIn("privapp-permissions-shizuku", fragment)
        self.assertIn(
            "WRITE_SECURE_SETTINGS", self.read("privapp-permissions-shizuku.xml")
        )
        for module in ("Shizuku-LICENSE", "Shizuku-API-LICENSE", "Shizuku-NOTICE"):
            self.assertIn(module, fragment)
        self.assertEqual(apps.verify(self.dest), [])

    def test_the_shizuku_apk_installs_on_the_server_partition(self):
        # The ROM cfaedd4 proved the server loop: the script reads
        # /system/priv-app/moe.shizuku.privileged.api/Shizuku.apk and the
        # server's linker namespace reads the /system/lib64 libraries the
        # module installs. The APK standing in /product ran in a classloader
        # namespace that cannot use them (UnsatisfiedLinkError). So the
        # privileged app installs on the system partition, beside its
        # libraries, with its privapp permissions on the same partition.
        self.apply(decl(shizuku=True))
        blueprint = self.read("Android.bp")

        def soong_block(marker: str) -> str:
            start = blueprint.index(marker)
            return blueprint[start : blueprint.index("\n}\n", start) + 3]

        shizuku = soong_block('name: "moe.shizuku.privileged.api"')
        self.assertIn("privileged: true", shizuku)
        self.assertNotIn("product_specific", shizuku)
        self.assertIn("product_specific", soong_block('name: "Obtainium"'))
        self.assertNotIn(
            "product_specific", soong_block('name: "privapp-permissions-shizuku"')
        )
        self.assertEqual(
            apps.installed_paths(self.dest),
            [
                "product/app/Obtainium/Obtainium.apk",
                "system/priv-app/moe.shizuku.privileged.api/Shizuku.apk",
            ],
        )
        script = (ROOT / "modules/apps/overlay/shizuku/shizuku.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("/system/priv-app/moe.shizuku.privileged.api/Shizuku.apk", script)

    def test_toggling_shizuku_off_removes_its_files(self):
        self.apply(decl(shizuku=True))
        self.apply(decl(shizuku=False))
        self.assertFalse((self.dest / "Shizuku.apk").exists())
        self.assertFalse((self.dest / "shizuku-libs").exists())
        self.assertFalse((self.dest / "privapp-permissions-shizuku.xml").exists())
        self.assertEqual(apps.verify(self.dest), [])

    def test_the_sources_and_the_entries_are_rendered(self):
        sources = [
            "https://e.test/a.json",
            {"url": "https://e.test/b.json", "sha256": "0" * 64},
        ]
        self.apply(
            decl(
                sources=sources,
                entries=[entry(), entry_url(package="net.example.other")],
            )
        )
        listed = self.read("obtainium-sources.list")
        self.assertIn("https://e.test/a.json", listed)
        self.assertIn("SHA256 " + "0" * 64 + " https://e.test/b.json", listed)
        rendered = json.loads(self.read("apps/com.nendo.argosy.json"))
        self.assertEqual(rendered["id"], "com.nendo.argosy")
        self.assertEqual(rendered["url"], "https://github.com/rommapp/argosy-launcher")
        self.assertEqual(rendered["categories"], ["Frontend"])
        fragment = self.read("product.mk")
        self.assertIn("obtainium-sources", fragment)
        self.assertIn("obtainium-apps-com.nendo.argosy", fragment)
        self.assertEqual(apps.verify(self.dest), [])

    def test_a_rerun_without_declaration_keeps_the_store(self):
        upstream = Upstream()
        self.apply(decl(sources=["https://e.test/a.json"]), upstream=upstream)
        before = len(upstream.asked)
        self.assertEqual(self.apply(None, upstream), ["Obtainium"])
        self.assertNotIn("obtainium.apk", " ".join(upstream.asked[before:]))
        self.assertEqual(apps.verify(self.dest), [])

    def test_no_declaration(self):
        self.refused("no declaration: pass --apps", None)
        self.assertIn("missing", apps.verify(self.dest)[0])
        self.assertEqual(apps.installed_paths(self.dest), [])

    def test_the_upstream_must_say_what_the_caller_declares(self):
        upstream = Upstream(obtainium=False)
        self.refused("unexpected API answer", decl(), upstream)

    def test_verify_reports_changes(self):
        self.apply(decl(sources=["https://e.test/a.json"], entries=[entry()]))
        other = decl(sources=["https://e.test/other.json"], entries=[entry()])
        self.assertIn("not the declared store", apps.verify(self.dest, other)[0])
        (self.dest / "product.mk").write_text("", encoding="utf-8")
        (self.dest / "Obtainium.apk").write_bytes(b"changed")
        (self.dest / "Obtainium-LICENSE.txt").unlink()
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
            mock.patch.dict("os.environ", {"GITHUB_TOKEN": "a-token"}),
        ):
            self.assertEqual(apps.apply(self.dest, decl(), "arm64-v8a"), ["Obtainium"])


class EntryTest(Temp):
    def test_the_rendered_entry_of_a_github_app(self):
        value = apps.list_entry(entry())
        self.assertEqual(value["id"], "com.nendo.argosy")
        self.assertEqual(value["url"], "https://github.com/rommapp/argosy-launcher")
        self.assertEqual(value["author"], "rommapp")
        self.assertEqual(value["categories"], ["Frontend"])
        self.assertEqual(
            json.loads(value["additionalSettings"])["shizukuPretendToBeGooglePlay"],
            False,
        )
        self.assertIn("overrideSource", value)
        self.assertIsNone(value["installedVersion"])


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
        tree = str(self.tree)
        declared = decl(sources=["https://e.test/a.json"], entries=[entry_url()])
        code, text = self.run_tool(
            "apply", tree, "--module", "apps", "--apps", declared
        )
        self.assertEqual(code, 0, text)
        self.assertIn("Obtainium", text)
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertEqual(code, 0, text)
        out = self.tmp / "out"
        out.mkdir()
        code, text = self.run_tool(
            "check-output", str(out), "--tree", tree, "--module", "apps"
        )
        self.assertIn("Obtainium.apk: missing from the build", text)
        (self.tree / "vendor/extra/apps/Obtainium.apk").unlink()
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertEqual(code, 1)
        (self.tree / "vendor/extra/apps/apps.lock.json").write_text("{", "utf-8")
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertIn("unreadable lock", text)
        code, text = self.run_tool("apply", tree, "--module", "apps")
        self.assertEqual(code, 2)

    def test_an_empty_store_tells_the_check_output(self):
        (self.tree / "vendor/extra/apps").mkdir(parents=True, exist_ok=True)
        (self.tree / "vendor/extra/apps/apps.lock.json").write_text(
            json.dumps({"sources": [], "apps": [], "shizuku": False, "records": []}),
            encoding="utf-8",
        )
        out = self.tmp / "out-empty"
        out.mkdir()
        code, text = self.run_tool(
            "check-output", str(out), "--tree", str(self.tree), "--module", "apps"
        )
        self.assertEqual(code, 1)
        self.assertIn("no app applied", text)

    def test_the_board_carries_no_module_policy_export(self):
        # The store's domain rides the platform-private neverallows patch (its
        # exec labels of the cfaedd4 fix); the module exports no sepolicy dir
        # any more, so the board block names no policy directory.
        tree = str(self.tree)
        declared = decl(sources=["https://e.test/a.json"], entries=[entry()])
        code, text = self.run_tool(
            "apply", tree, "--module", "apps", "--apps", declared
        )
        self.assertEqual(code, 0, text)
        board = (self.tree / integrate.BOARD).read_text(encoding="utf-8")
        self.assertNotIn("SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS", board)
        code, text = self.run_tool("verify", tree, "--module", "apps")
        self.assertEqual(code, 0, text)

    def test_apps_only_for_the_generator(self):
        code, text = self.run_tool(
            "apply", str(self.tree), "--module", "defaults", "--apps", "{}"
        )
        self.assertEqual(code, 2)
        self.assertIn("takes no apps", text)

    def test_abi(self):
        self.assertEqual(integrate.target_abi(self.tree, "x86_64"), "x86_64")
        self.assertEqual(integrate.target_abi(self.tree, "auto"), "arm64-v8a")
        self.assertEqual(integrate.target_abi(self.tmp / "none", "auto"), "")

    def test_use_linux_android_passes_the_apps(self):
        declared = decl(entries=[entry()])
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

    def test_the_sync_container_forwards_the_token_by_name(self):
        # Audit L61 4.3: the caller token is forwarded by name only, and only
        # to the repo sync the tools run.
        runner = use_linux_android.Runner("podman", "image", self.tree, ROOT)
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "secret"}):
            argv, _ = runner.command(["repo", "sync", "-c"], token=True)
        self.assertIn("GITHUB_TOKEN", argv)
        self.assertNotIn("secret", " ".join(argv))

    def test_the_other_containers_do_not_forward_the_token(self):
        runner = use_linux_android.Runner("podman", "image", self.tree, ROOT)
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "secret"}):
            argv, _ = runner.command(["python3"])
        self.assertNotIn("GITHUB_TOKEN", argv)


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


class PatchTest(Temp):
    """The neverallow patch: exemptions, fixture application, final newline."""

    def setUp(self):
        super().setUp()
        path = ROOT / "modules/apps/overlay/sepolicy-neverallows.patch"
        self.patch = path.read_text(encoding="utf-8")

    def test_the_exemptions(self):
        self.assertEqual(self.patch.count("+  -obtainium_prefs"), 8)
        self.assertIn("type obtainium_prefs, domain, coredomain;", self.patch)
        self.assertIn("typeattribute obtainium_prefs mlstrustedsubject;", self.patch)
        self.assertNotIn("astraloid", self.patch)

    def test_the_prefs_grants_carry_no_duplicate_getattr(self):
        # create_dir_perms already contains getattr (rw_dir_perms = r_dir_perms
        # + w_dir_perms, and r_dir_perms holds getattr): the seeding needs the
        # one create_dir_perms line, not a second getattr rule (L64 2.2).
        self.assertNotIn(
            "+allow obtainium_prefs app_data_file:dir getattr;", self.patch
        )

    def test_the_store_grants_stay_the_feature_contracts(self):
        # The fetch runs when the caller's image ships a fetch tool (README,
        # "The list on the device"): netdomain and the toybox/shell exec stay,
        # whatever the base image ships today.
        self.assertIn("typeattribute obtainium_applist netdomain;", self.patch)
        self.assertIn(
            "allow obtainium_applist shell_exec:file rx_file_perms;", self.patch
        )
        self.assertIn(
            "allow obtainium_applist toolbox_exec:file rx_file_perms;", self.patch
        )
        self.assertIn("allow obtainium_applist self:capability chown;", self.patch)

    def test_the_paths_of_a_diff_include_its_deletions(self):
        patch = self.tmp / "paths.patch"
        patch.write_text(
            "diff --git a/private/domain.te b/private/domain.te\n"
            'diff --git "a/quoted path.te" "b/quoted path.te"\n'
            "diff --git a/private/gone.te b/dev/null\n",
            encoding="utf-8",
        )
        self.assertEqual(
            apps._patch_files(patch),
            ["private/domain.te", "private/gone.te"],
        )

    def test_the_patch_applies_to_the_upstream_blocks(self):
        domain = self.fixture(
            [
                (
                    1768,
                    [
                        "  -appdomain",
                        "  -artd # compile secondary dex files",
                        "  -installd # creation of sandbox",
                        "} {",
                        "  privapp_data_file",
                        "  app_data_file",
                    ],
                ),
                (
                    1799,
                    [
                        "  -system_server",
                        "  -zygote",
                        "  -zygote_next",
                        "} {",
                        "  privapp_data_file",
                        "  app_data_file",
                    ],
                ),
                (
                    1841,
                    [
                        "  -artd # compile secondary dex files",
                        "  -installd",
                        "  -rs # spawned by appdomain, so carryover the exception above",
                        "} {",
                        "  privapp_data_file",
                        "  app_data_file",
                    ],
                ),
                (
                    1865,
                    [
                        "  -artd # compile secondary dex files",
                        "  -installd",
                        "  -rs # spawned by appdomain, so carryover the exception above",
                        "} {",
                        "  privapp_data_file",
                        "  app_data_file",
                    ],
                ),
                (
                    1876,
                    [
                        "  -appdomain",
                        "  -artd # compile secondary dex files",
                        "  -installd # creation of sandbox",
                        "} {",
                        "  privapp_data_file",
                        "  app_data_file",
                    ],
                ),
            ],
            total=1900,
        )
        mls = self.fixture(
            [
                (
                    6,
                    [
                        "",
                        "neverallow {",
                        "  mlstrustedsubject",
                        "  -artd # compile secondary dex files",
                        "  -installd",
                        "  -mediaprovider_app",
                    ],
                ),
                (
                    17,
                    [
                        "neverallow {",
                        "  mlstrustedsubject",
                        "  -artd # compile secondary dex files",
                        "  -installd",
                        "  -mediaprovider_app",
                    ],
                ),
                (
                    38,
                    [
                        "",
                        "neverallow {",
                        "  mlstrustedsubject",
                        "  -artd # compile secondary dex files",
                        "  -installd",
                        "  -mediaprovider_app",
                    ],
                ),
            ],
            total=60,
        )
        repo = self.tmp / "sepolicy"
        (repo / "private").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "private/domain.te").write_text(domain, encoding="utf-8")
        (repo / "private/mlstrustedsubject.te").write_text(mls, encoding="utf-8")
        # The private/file_contexts tail the patch's labels sit on.
        (repo / "private/file_contexts").write_text(
            "#############################\n"
            "# For casefolding_remover\n"
            "/system/bin/casefolding_remover"
            " u:object_r:casefolding_remover_exec:s0\n",
            encoding="utf-8",
        )
        (repo / "contexts").mkdir()
        (repo / "contexts/file_contexts_test_data").write_text(
            test_data_excerpt(), encoding="utf-8"
        )
        git = ["git", "-C", str(repo)]
        subprocess.run(
            [
                *git,
                "apply",
                "--check",
                str(ROOT / "modules/apps/overlay/sepolicy-neverallows.patch"),
            ],
            check=True,
            capture_output=True,
        )
        truncated = self.tmp / "truncated.patch"
        truncated.write_text(self.patch.rstrip("\n"), encoding="utf-8")
        probe = subprocess.run(
            [*git, "apply", "--check", str(truncated)],
            check=False,
            capture_output=True,
        )
        self.assertNotEqual(probe.returncode, 0)

    def fixture(self, hunks, total):
        lines = ["# filler" for _ in range(total)]
        for line, context in hunks:
            for offset, text in enumerate(context):
                lines[line - 1 + offset] = text
        return "\n".join(lines) + "\n"


class StorePatchFlowTest(Temp):
    """The tree patch end to end: off, applied, mixed; apply, restore, main."""

    def setUp(self):
        super().setUp()
        # the template instance itself holds its tmp: keep it alive
        self.template = StorePatchTest(methodName="setUp")
        self.template.setUp()
        self.root, self.sep, self.dest = (
            self.template.root,
            self.template.sep,
            self.template.dest,
        )

    def test_off_state_is_detected_and_applied(self):
        self.assertEqual(apps._patch_state(self.root, self.dest / apps.PATCH), "off")
        apps._apply_sepolicy(self.root, self.dest)
        self.assertEqual(
            apps._patch_state(self.root, self.dest / apps.PATCH), "applied"
        )

    def test_restore_and_the_mixed_state(self):
        apps._apply_sepolicy(self.root, self.dest)
        subprocess.run(
            ["git", "-C", str(self.sep), "checkout", "-q", "--", "private/domain.te"],
            check=True,
            capture_output=True,
        )
        self.assertEqual(apps._patch_state(self.root, self.dest / apps.PATCH), "mixed")
        with self.assertRaises(apps.AppsError):
            apps._apply_sepolicy(self.root, self.dest)
        # The half state restores itself unattended: the files the patch names
        # to their checked-out state (the way a by-file restore of another
        # patch layer on the same files leaves the tree), the file the patch
        # created removed, and nothing else touched.
        (self.sep / "private/keep.txt").write_text("untouched\n", encoding="utf-8")
        self.assertEqual(
            apps.sepolicy_restore(self.root, self.dest), "restored by file"
        )
        self.assertEqual(apps._patch_state(self.root, self.dest / apps.PATCH), "off")
        self.assertFalse((self.sep / "private/obtainium_prefs.te").exists())
        self.assertTrue((self.sep / "private/keep.txt").exists())
        status = subprocess.run(
            ["git", "-C", str(self.sep), "status", "--porcelain", "-uno"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(status.strip(), "", "the restore left tracked residue")
        # The pristine checkout applies cleanly; the restore then takes it off.
        apps._apply_sepolicy(self.root, self.dest)
        self.assertEqual(
            apps.sepolicy_restore(self.root, self.dest),
            "restored",
        )
        self.assertEqual(
            apps.sepolicy_restore(self.root, self.dest),
            "nothing to restore (off)",
        )
        code = apps.main(["sepolicy-restore", "--tree", str(self.root)])
        self.assertEqual(code, 0)

    def test_a_creation_with_foreign_content_restores_by_file(self):
        # A patch whose only name is a creation, with the file standing at
        # content no patch wrote: it cannot reverse or reapply, and it has
        # nothing tracked to check out: the restore removes it and touches
        # nothing else (the modified unrelated file survives).
        dir2 = self.root / "vendor/extra/only"
        dir2.mkdir(parents=True)
        (dir2 / apps.PATCH).write_text(
            "diff --git a/private/only.te b/private/only.te\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/private/only.te\n"
            "@@ -0,0 +1 @@\n"
            "+type only_t;\n",
            encoding="utf-8",
        )
        (self.sep / "private/only.te").write_text("type foreign_t;\n", encoding="utf-8")
        (self.sep / "private/domain.te").write_text(
            (self.sep / "private/domain.te").read_text(encoding="utf-8")
            + "\n# unrelated\n",
            encoding="utf-8",
        )
        self.assertEqual(apps._patch_state(self.root, dir2 / apps.PATCH), "mixed")
        self.assertEqual(apps.sepolicy_restore(self.root, dir2), "restored by file")
        self.assertFalse((self.sep / "private/only.te").exists())
        self.assertIn(
            "# unrelated\n",
            (self.sep / "private/domain.te").read_text(encoding="utf-8"),
        )

    def test_the_by_file_reset_is_verified(self):
        # A hunk the by-file reset does not parse (a path with a space) keeps
        # its content on the tree: the restore must refuse the half state the
        # reset leaves, instead of claiming it restored.
        odd = self.sep / "odd name.te"
        odd.write_text("allow odd one;\n", encoding="utf-8")
        twin = self.sep / "odd2.te"
        twin.write_text("allow odd two;\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(self.sep), "add", "-A"], check=True, capture_output=True
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.sep),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "odd",
            ],
            check=True,
            capture_output=True,
        )
        odd.write_text("allow odd one x;\n", encoding="utf-8")
        twin.write_text("allow odd two x;\n", encoding="utf-8")
        (self.dest / apps.PATCH).write_text(
            subprocess.run(
                ["git", "-C", str(self.sep), "diff", "--", "odd name.te", "odd2.te"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout,
            encoding="utf-8",
        )
        apps._apply_sepolicy(self.root, self.dest)
        twin.write_text("allow odd two;\n", encoding="utf-8")
        self.assertEqual(apps._patch_state(self.root, self.dest / apps.PATCH), "mixed")
        with self.assertRaises(apps.AppsError) as caught:
            apps.sepolicy_restore(self.root, self.dest)
        self.assertIn("the by-file reset cannot clear", str(caught.exception))
        self.assertEqual(odd.read_text(encoding="utf-8"), "allow odd one x;\n")

    def test_without_the_patch_or_without_the_checkout(self):
        (self.dest / apps.PATCH).unlink()
        self.assertEqual(
            apps.sepolicy_restore(self.root, self.dest),
            "no patch in the module directory",
        )
        code = apps.main(["sepolicy-restore", "--tree", str(self.root)])
        self.assertEqual(code, 0)

    def test_the_apply_passes_the_tree_root(self):
        # The caller's own computation: dest.parent.parent.parent is the
        # tree root; the previous parent stopped at vendor, the patch state
        # answered notree and the labels never landed in the build
        # (Astraloid ROM 52082744385).
        self.assertEqual(
            apps.apply(self.dest, decl(), "arm64-v8a", Upstream()),
            ["Obtainium"],
        )
        self.assertEqual(
            apps._patch_state(self.root, self.dest / apps.PATCH), "applied"
        )
        self.assertEqual(apps.sepolicy_restore(self.root, self.dest), "restored")
        self.assertEqual(apps._patch_state(self.root, self.dest / apps.PATCH), "off")


class UpstreamRules(unittest.TestCase):
    """Every upstream rule of acquire, unit, with Upstream pages."""

    def refused_pages(self, message, pages, shizuku=False):
        upstream = Upstream()
        for url, body in pages:
            upstream.pages[url] = lambda body=body: body
        with self.assertRaises(apps.AppsError) as caught:
            apps.apply(
                self.dest,
                decl(shizuku=shizuku),
                "arm64-v8a",
                upstream,
            )
        self.assertIn(message, str(caught.exception))

    def setUp(self):
        self.dest = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dest, True)

    def test_the_upstream_rules(self):
        self.refused_pages(
            "unreadable API",
            [("https://api.github.com/repos/ImranR98/Obtainium/releases/latest", b"<")],
        )
        self.refused_pages(
            "unexpected API answer",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/releases/latest",
                    b"[]",
                )
            ],
        )
        self.refused_pages(
            "0 assets",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/releases/latest",
                    json.dumps({"tag_name": "v2", "assets": []}).encode(),
                ),
            ],
        )
        self.refused_pages(
            "2 assets",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/releases/latest",
                    json.dumps(
                        {
                            "tag_name": "v2",
                            "assets": [
                                {"name": "app-arm64-v8a-release.apk"},
                                {"name": "app-arm64-v8a-release.apk"},
                            ],
                        }
                    ).encode(),
                ),
            ],
        )
        self.refused_pages(
            "publishes no SHA-256 digest",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/releases/latest",
                    json.dumps(
                        {
                            "tag_name": "v2",
                            "assets": [
                                {
                                    "name": "app-arm64-v8a-release.apk",
                                    "browser_download_url": "https://example.org/obtainium.apk",
                                }
                            ],
                        }
                    ).encode(),
                ),
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/license?ref=v2",
                    json.dumps(
                        {
                            "license": {"spdx_id": "GPL-3.0"},
                            "download_url": "https://example.org/obtainium-license",
                            "sha": blob(LICENSE),
                        }
                    ).encode(),
                ),
                ("https://example.org/obtainium-license", LICENSE),
            ],
        )
        self.refused_pages(
            "license is MIT",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/license?ref=v2",
                    json.dumps(
                        {
                            "license": {"spdx_id": "MIT"},
                            "download_url": "https://example.org/obtainium-license",
                            "sha": blob(LICENSE),
                        }
                    ).encode(),
                ),
                ("https://example.org/obtainium-license", LICENSE),
            ],
        )
        self.refused_pages(
            "the license text does not match its blob hash",
            [
                (
                    "https://api.github.com/repos/ImranR98/Obtainium/license?ref=v2",
                    json.dumps(
                        {
                            "license": {"spdx_id": "GPL-3.0"},
                            "download_url": "https://example.org/obtainium-license",
                            "sha": "0" * 40,
                        }
                    ).encode(),
                ),
                ("https://example.org/obtainium-license", LICENSE),
            ],
        )

    def test_the_declared_digest_rules(self):
        # A declared sha256 the release digest contradicts.
        upstream = Upstream()
        entry_one = {
            "name": "One",
            "package": "org.example.one",
            "license": "GPL-3.0",
            "github": "ImranR98/Obtainium",
            "asset": "app-{abi}-release.apk",
            "sha256": sha(b"other"),
        }
        with self.assertRaises(apps.AppsError) as caught:
            apps.resolve_github(entry_one, "arm64-v8a", upstream)
        self.assertIn("declared sha256", str(caught.exception))


class ModuleUnitTest(UpstreamRules):
    """The guards of the tools, unit by unit."""

    def refus(self, fn, message, *args):
        with self.assertRaises(apps.AppsError) as caught:
            fn(*args)
        self.assertIn(message, str(caught.exception))

    def test_the_url_and_category_guards(self):
        self.refus(apps.check_url, "is not an HTTPS URL", 3, "w")
        self.refus(apps.check_url, "is not an HTTPS URL", "x" * 2049, "w")
        self.refus(
            apps.check_entry,
            "category",
            {"name": "A", "package": "a.b", "github": "o/r", "category": 4},
            "w",
        )
        self.refus(
            apps.check_entry,
            "category",
            {"name": "A", "package": "a.b", "github": "o/r", "category": "a b"},
            "w",
        )

    def test_the_upstream_and_hash_guards(self):
        self.refus(
            apps._api, "unreadable API answer", lambda _url: b"<", "o/r/releases"
        )
        self.refus(
            apps._api, "unexpected API answer", lambda _url: b"[]", "o/r/releases"
        )
        self.refus(apps._checked, "SHA-256 is", b"junk", sha(b"x"), "label")
        upstream = Upstream()
        entry_one = {
            "name": "Obtainium",
            "package": "dev.imranr.obtainium",
            "license": "GPL-3.0",
            "github": "ImranR98/Obtainium",
            "asset": "app-{abi}-release.apk",
            "extract_libs": apps.SHIZUKU_LIBS,
        }
        self.refus(apps.resolve_github, "needs the abi option", entry_one, "", upstream)
        sparse = Upstream()
        sparse.pages = {
            "https://api.github.com/repos/ImranR98/Obtainium/releases/latest": lambda: (
                json.dumps({"tag_name": "v2", "assets": []}).encode()
            ),
        }
        self.refus(apps.resolve_github, "0 assets", entry_one, "arm64-v8a", sparse)
        twin = Upstream()
        twin.pages = {
            "https://api.github.com/repos/ImranR98/Obtainium/releases/latest": lambda: (
                json.dumps(
                    {
                        "tag_name": "v2",
                        "assets": [
                            {"name": "app-arm64-v8a-release.apk"},
                            {"name": "app-arm64-v8a-release.apk"},
                        ],
                    }
                ).encode()
            ),
        }
        twin = Upstream()
        body = json.dumps(
            {
                "tag_name": "v2",
                "assets": [
                    {
                        "name": "app-arm64-v8a-release.apk",
                        "digest": f"sha256:{sha(OBTAINIUM_APK)}",
                        "browser_download_url": "https://example.org/o.apk",
                    },
                    {"name": "app-arm64-v8a-release.apk"},
                ],
            }
        ).encode()
        twin.pages = {
            "https://api.github.com/repos/ImranR98/Obtainium/releases/latest": lambda: (
                body
            ),
        }
        self.refus(apps.resolve_github, "2 assets", entry_one, "arm64-v8a", twin)


class LastBranchTest(Temp):
    def setUp(self):
        super().setUp()
        self.dest.mkdir()

    def test_the_manifest_and_zip_guards(self):
        # An APK whose manifest lacks the package, and bytes without a zip.
        import io

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "AndroidManifest.xml", b"other.package", zipfile.ZIP_DEFLATED
            )
            archive.writestr("classes.dex", b"dex", zipfile.ZIP_DEFLATED)
        body = buffer.getvalue()
        upstream = Upstream()
        upstream.pages = {
            "https://api.github.com/repos/ImranR98/Obtainium/releases/latest": lambda: (
                json.dumps(
                    {
                        "tag_name": "v2",
                        "assets": [
                            {
                                "name": "app-arm64-v8a-release.apk",
                                "digest": "sha256:" + sha(body),
                                "browser_download_url": "https://example.org/obtainium.apk",
                            }
                        ],
                    }
                ).encode()
            ),
            "https://api.github.com/repos/ImranR98/Obtainium/license?ref=v2": lambda: (
                json.dumps(
                    {
                        "license": {"spdx_id": "GPL-3.0"},
                        "download_url": "https://example.org/obtainium-license",
                        "sha": blob(LICENSE),
                    }
                ).encode()
            ),
            "https://example.org/obtainium-license": lambda: LICENSE,
            "https://example.org/obtainium.apk": lambda: body,
        }
        with self.assertRaises(apps.AppsError) as caught:
            apps.apply(self.dest, decl(), "arm64-v8a", upstream)
        self.assertIn("not in the APK manifest", str(caught.exception))

    def test_the_direct_url_acquire(self):
        # An entry served from its fixed URL: the GitHub API is never asked.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "AndroidManifest.xml",
                "org.example.one".encode("utf-16-le"),
                zipfile.ZIP_DEFLATED,
            )
            archive.writestr("classes.dex", b"dex", zipfile.ZIP_DEFLATED)
        served = buffer.getvalue()
        entry = {
            "name": "One",
            "package": "org.example.one",
            "license": "GPL-3.0",
            "url": "https://example.org/one.apk",
            "sha256": sha(served),
            "license_url": "https://example.org/license",
            "license_sha256": sha(b"license bytes"),
        }
        asked = []

        def get(url):
            if "license" in url:
                return b"license bytes"
            asked.append(url)
            return served

        self.assertEqual(
            apps.acquire(entry, self.dest, "arm64-v8a", get)["declared"]["name"],
            "One",
        )
        self.assertNotIn("https://api.github.com", ",".join(asked))

    def test_the_restore_without_the_checkout_or_the_patch(self):
        tree = self.tmp / "deep"
        tree.mkdir()
        self.assertEqual(
            apps.sepolicy_restore(tree),
            "no system/sepolicy checkout in the tree",
        )

    def test_the_cli_paths(self):
        # The argparse usage, and the entry point of the tool.
        with self.assertRaises(SystemExit) as caught:
            apps.main(["sepolicy-restore"])
        self.assertEqual(caught.exception.code, 2)

    def test_the_cli_as_a_script_is_unreachable_here(self):
        return None

    def test_the_extract_count_guard(self):
        # A lib missing from the APK for this ABI: the count guard refuses.
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "AndroidManifest.xml",
                "moe.shizuku.privileged.api".encode("utf-16-le"),
                zipfile.ZIP_DEFLATED,
            )
            archive.writestr("classes.dex", b"dex", zipfile.ZIP_DEFLATED)
            archive.writestr("lib/x86/libadb.so", b"so", zipfile.ZIP_STORED)
        served = buffer.getvalue()
        upstream = Upstream()
        upstream.pages.update(
            {
                "https://api.github.com/repos/thedjchi/Shizuku/releases/latest": lambda: (
                    json.dumps(
                        {
                            "tag_name": "v13",
                            "assets": [
                                {
                                    "name": "shizuku-v13.apk",
                                    "digest": "sha256:" + sha(served),
                                    "browser_download_url": "https://example.org/shizuku.apk",
                                }
                            ],
                        }
                    ).encode()
                ),
                "https://example.org/shizuku.apk": lambda: served,
            }
        )
        with self.assertRaises(apps.AppsError) as caught:
            apps.apply(self.dest, decl(shizuku=True), "arm64-v8a", upstream)
        self.assertIn("the APK ships 0 libadb.so for arm64-v8a", str(caught.exception))

    def test_the_unparsable_apk(self):
        # Bytes that are not a zip at all: the APK is refused, never installed.
        upstream = Upstream(shizuku=False)
        upstream.pages.update(
            {
                "https://api.github.com/repos/ImranR98/Obtainium/releases/latest": lambda: (
                    json.dumps(
                        {
                            "tag_name": "v2",
                            "assets": [
                                {
                                    "name": "app-arm64-v8a-release.apk",
                                    "digest": "sha256:" + sha(b"junk bytes"),
                                    "browser_download_url": "https://example.org/obtainium.apk",
                                }
                            ],
                        }
                    ).encode()
                ),
                "https://example.org/obtainium.apk": lambda: b"junk bytes",
            }
        )
        with self.assertRaises(apps.AppsError) as caught:
            apps.acquire(apps.OBTAINIUM, self.dest, "arm64-v8a", upstream)
        self.assertIn("not a usable APK", str(caught.exception))

    def test_the_lock_type_guard(self):
        # A lock whose sources are not a list: refused, never silently kept.
        self.dest.mkdir(parents=True, exist_ok=True)
        (self.dest / apps.LOCK).write_text(
            json.dumps({"sources": {}, "apps": [], "shizuku": False, "records": []}),
            encoding="utf-8",
        )
        with self.assertRaises(apps.AppsError) as caught:
            apps.read_lock(self.dest)
        self.assertIn("not this module's lock", str(caught.exception))

    def test_the_main_restores_the_half_state(self):
        template = StorePatchTest(methodName="setUp")
        template.setUp()
        self.addCleanup(template.doCleanups)
        apps._apply_sepolicy(template.root, template.dest)
        subprocess.run(
            [
                "git",
                "-C",
                str(template.sep),
                "checkout",
                "-q",
                "--",
                "private/domain.te",
            ],
            check=True,
            capture_output=True,
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = apps.main(
                [
                    "sepolicy-restore",
                    "--tree",
                    str(template.root),
                    "--dest",
                    str(template.dest),
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "restored by file")
        self.assertFalse(
            (template.sep / "private/obtainium_prefs.te").exists(),
            "the file only the patch introduces stays behind",
        )

    def test_the_tool_entry_point(self):
        with (
            mock.patch.object(
                sys,
                "argv",
                ["apps_module.py", "sepolicy-restore", "--tree", str(self.tmp)],
            ),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(ROOT / "tools/apps_module.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)

    def test_the_test_file_entry_point(self):
        seen = []
        with mock.patch.object(unittest, "main", lambda *a, **k: seen.append(True)):
            runpy.run_path(str(ROOT / "tests/test_apps_module.py"), run_name="__main__")
        self.assertEqual(seen, [True])


class StoreTest(Temp):
    """The device service, its parser and its merge rules, on a fake storage."""

    def test_the_store_script(self):
        result = subprocess.run(
            ["bash", str(ROOT / "modules/apps/tests/store.sh")],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class EdgeRefusalTest(Temp):
    """The remaining branches: bad-CRC extraction, foreign or broken locks,
    the main of the tool, and verify reporting a drifted lib or patch."""

    def test_the_extraction_of_a_corrupt_member_is_a_logged_error(self):
        # A zip whose library carries a broken CRC: read() refuses it, and the
        # error the store logs names the library.
        apk_path = self.tmp / "Shizuku.apk"
        with zipfile.ZipFile(apk_path, "w") as archive:
            archive.writestr(
                "AndroidManifest.xml",
                "moe.shizuku.privileged.api".encode("utf-16-le"),
                zipfile.ZIP_DEFLATED,
            )
            archive.writestr("classes.dex", b"dex", zipfile.ZIP_DEFLATED)
            for lib in ("libadb", "librish", "libshizuku"):
                archive.writestr(
                    "lib/arm64-v8a/" + lib + ".so",
                    b"x7fELF" + lib.encode(),
                    zipfile.ZIP_STORED,
                )
        raw = bytearray(apk_path.read_bytes())
        # Flip a byte of the libadb data: read() then hits a CRC mismatch.
        start = raw.find(b"lib/arm64-v8a/libadb.so") + 24
        raw[start] = raw[start] ^ 0xFF
        corrupted = bytes(raw)
        apk_path.write_bytes(corrupted)
        upstream = Upstream()
        upstream.pages.update(
            {
                "https://api.github.com/repos/thedjchi/Shizuku/releases/latest": lambda: (
                    json.dumps(
                        {
                            "tag_name": "v13",
                            "assets": [
                                {
                                    "name": "shizuku-v13.apk",
                                    "digest": "sha256:" + sha(corrupted),
                                    "browser_download_url": "https://example.org/shizuku.apk",
                                }
                            ],
                        }
                    ).encode()
                ),
                "https://example.org/shizuku.apk": lambda: corrupted,
            }
        )
        with self.assertRaises(apps.AppsError) as caught:
            apps.apply(self.dest, decl(shizuku=True), "arm64-v8a", upstream)
        self.assertIn("cannot extract libadb.so", str(caught.exception))

    def test_the_lock_rules_of_foreign_locks(self):
        self.dest.mkdir()
        # A lock whose records name an unknown app, and one with a wrong type.
        (self.dest / apps.LOCK).write_text(
            json.dumps(
                {
                    "sources": [],
                    "apps": [],
                    "shizuku": False,
                    "records": [{"declared": {**apps.OBTAINIUM, "name": "X"}}],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        with self.assertRaises(apps.AppsError) as caught:
            apps.read_lock(self.dest)
        self.assertIn("unreadable lock", str(caught.exception))
        (self.dest / apps.LOCK).write_text(
            json.dumps({"sources": {}, "apps": [], "shizuku": False}),
            encoding="utf-8",
        )
        with self.assertRaises(apps.AppsError):
            apps.read_lock(self.dest)

    def test_the_main_of_the_tool(self):
        parser = apps.main
        with self.assertRaises(SystemExit) as caught:
            parser(["sepolicy-restore"])
        self.assertEqual(caught.exception.code, 2)

    def test_the_subcommand_without_the_tool(self):
        # The CLI without a subcommand refuses (argparse), proven through main.
        with self.assertRaises(SystemExit) as caught:
            apps.main([])
        self.assertEqual(caught.exception.code, 2)

    def test_verify_reports_a_drifted_lib_and_an_unapplied_patch(self):
        apps.apply(self.dest, decl(shizuku=True), "arm64-v8a", Upstream())
        lib = self.dest / "shizuku-libs/libadb.so"
        lib.write_bytes(b"drifted")
        patch_text = (
            ROOT / "modules/apps/overlay/sepolicy-neverallows.patch"
        ).read_text(encoding="utf-8")
        (self.dest / apps.PATCH).write_text(patch_text, encoding="utf-8")
        # verify reads the tree the dest sits in: a sepolicy checkout that
        # the patch was never applied to.
        tree = self.tmp / "tree"
        (tree / "system/sepolicy").mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-q", str(tree / "system/sepolicy")],
            check=True,
            capture_output=True,
        )
        shutil.move(str(self.dest), str(tree / "vendor/extra/apps"))
        problems = apps.verify(tree / "vendor/extra/apps")
        self.assertTrue(any("libadb.so" in p for p in problems), problems)
        self.assertTrue(any("not applied to the tree" in p for p in problems), problems)


class StorePatchTest(Temp):
    """The neverallow patch on a real git checkout: state, apply and restore."""

    def setUp(self):
        super().setUp()
        self.patch_file = ROOT / "modules/apps/overlay/sepolicy-neverallows.patch"
        root = self.tmp / "tree"
        sep = root / "system/sepolicy"
        (sep / "private").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(sep)], check=True, capture_output=True)
        # the private/file_contexts tail the patch's labels sit on
        (sep / "private/file_contexts").write_text(
            "#############################\n"
            "# For casefolding_remover\n"
            "/system/bin/casefolding_remover"
            " u:object_r:casefolding_remover_exec:s0\n",
            encoding="utf-8",
        )
        (sep / "contexts").mkdir(parents=True)
        (sep / "contexts/file_contexts_test_data").write_text(
            test_data_excerpt(), encoding="utf-8"
        )
        (sep / "private/domain.te").write_text(
            self.fixture(
                [
                    (
                        1768,
                        [
                            "  -appdomain",
                            "  -artd # compile secondary dex files",
                            "  -installd # creation of sandbox",
                            "} {",
                            "  privapp_data_file",
                            "  app_data_file",
                        ],
                    ),
                    (
                        1799,
                        [
                            "  -system_server",
                            "  -zygote",
                            "  -zygote_next",
                            "} {",
                            "  privapp_data_file",
                            "  app_data_file",
                        ],
                    ),
                    (
                        1841,
                        [
                            "  -artd # compile secondary dex files",
                            "  -installd",
                            (
                                "  -rs # spawned by appdomain, so carryover the "
                                "exception above"
                            ),
                            "} {",
                            "  privapp_data_file",
                            "  app_data_file",
                        ],
                    ),
                    (
                        1865,
                        [
                            "  -artd # compile secondary dex files",
                            "  -installd",
                            (
                                "  -rs # spawned by appdomain, so carryover the "
                                "exception above"
                            ),
                            "} {",
                            "  privapp_data_file",
                            "  app_data_file",
                        ],
                    ),
                    (
                        1876,
                        [
                            "  -appdomain",
                            "  -artd # compile secondary dex files",
                            "  -installd # creation of sandbox",
                            "} {",
                            "  privapp_data_file",
                            "  app_data_file",
                        ],
                    ),
                ],
                total=1900,
            ),
            encoding="utf-8",
        )
        (sep / "private/mlstrustedsubject.te").write_text(
            self.fixture(
                [
                    (
                        6,
                        [
                            "",
                            "neverallow {",
                            "  mlstrustedsubject",
                            "  -artd # compile secondary dex files",
                            "  -installd",
                            "  -mediaprovider_app",
                        ],
                    ),
                    (
                        17,
                        [
                            "neverallow {",
                            "  mlstrustedsubject",
                            "  -artd # compile secondary dex files",
                            "  -installd",
                            "  -mediaprovider_app",
                        ],
                    ),
                    (
                        38,
                        [
                            "",
                            "neverallow {",
                            "  mlstrustedsubject",
                            "  -artd # compile secondary dex files",
                            "  -installd",
                            "  -mediaprovider_app",
                        ],
                    ),
                ],
                total=60,
            ),
            encoding="utf-8",
        )
        git = ["git", "-C", str(sep)]
        subprocess.run(
            [*git, "add", "private", "contexts"], check=True, capture_output=True
        )
        subprocess.run(
            [
                *git,
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@localhost",
                "commit",
                "-qm",
                "upstream",
            ],
            check=True,
            capture_output=True,
        )
        dest = root / "vendor/extra/apps"
        dest.mkdir(parents=True)
        shutil.copy(self.patch_file, dest / apps.PATCH)
        self.root, self.sep, self.dest = root, sep, dest

    def fixture(self, hunks, total):
        lines = ["# filler" for _ in range(total)]
        for line, context in hunks:
            for offset, text in enumerate(context):
                lines[line - 1 + offset] = text
        return "\n".join(lines) + "\n"


if __name__ == "__main__":
    unittest.main()


class NativeCompileTest(Temp):
    """Every C source the module adds compiles with the flags its Blueprint
    names: -Wall -Wextra -Werror, plus a forced <limits.h> include for the
    parser, since a toolchain that exposes the POSIX limits defines the
    macros the file declares (ROM run 51897033810 died on exactly that)."""

    def compile_c(self, sources, cflags=(), include=(), forced=()):
        # clang: the compiler the soong compile uses; CC overrides it. A
        # missing compiler fails the test, it is never skipped.
        cc = os.environ.get("CC", "clang")
        self.assertTrue(
            shutil.which(cc),
            "no " + cc + " found: set CC to the host compiler",
        )
        command = [
            cc,
            "-Wall",
            "-Wextra",
            "-Werror",
            *(cflags or ()),
            *(f"-I{item}" for item in include),
            *(f"-include{item}" for item in forced),
            "-fsyntax-only",
            *sources,
        ]
        return subprocess.run(
            command,
            cwd=str(ROOT / "modules/apps/overlay"),
            check=False,
            capture_output=True,
            text=True,
        )

    def test_every_module_init_service_has_its_exec_label(self):
        # The ROM on cfaedd4 (156ea02): init could not execv
        # /system_ext/bin/obtainium-store (avc denied the transition init ->
        # obtainium_applist, the binary labelled system_file, no
        # file_contexts entry) and could not setexeccon u:r:obtainium_prefs:s0
        # (the transition init -> obtainium_prefs unpermitted). Every init
        # seclabel domain of the module therefore carries its exec type in
        # the patch its module applies, and the patch labels each module
        # binary and its test-data entry.
        patch = (ROOT / "modules/apps/overlay/sepolicy-neverallows.patch").read_text(
            encoding="utf-8"
        )
        for domain, binary, exec_type, service in (
            (
                "obtainium_applist",
                "/system_ext/bin/obtainium-store",
                "obtainium_applist_exec",
                (ROOT / "modules/apps/overlay/obtainium/store.rc"),
            ),
            (
                "obtainium_prefs",
                "/system_ext/bin/obtainium-prefs",
                "obtainium_prefs_exec",
                (ROOT / "modules/apps/overlay/obtainium/prefs/obtainium-prefs.rc"),
            ),
        ):
            self.assertIn(
                "seclabel u:r:" + domain + ":s0", service.read_text(encoding="utf-8")
            )
            self.assertIn(
                f"type {exec_type}, exec_type, file_type, system_file_type;", patch
            )
            self.assertIn(f"init_daemon_domain({domain})", patch)
            self.assertIn(binary + " u:object_r:" + exec_type + ":s0", patch)
            # plat_file_contexts_data_test checkfc -t's every file_contexts
            # entry against its line in contexts/file_contexts_test_data
            # (ROM run 49040989135): the patch must add that line too.
            self.assertIn(binary.ljust(66) + exec_type, patch)

    def test_the_parser_compiles_with_the_posix_limits_present(self):
        done = self.compile_c(["obtainium/parse.c"], forced=("limits.h",))
        self.assertEqual(done.returncode, 0, f"{done.stderr}{done.stdout}")
        self.assertNotIn("macro redefined", done.stderr)

    def test_the_parser_compiles_without_any_forced_header(self):
        done = self.compile_c(["obtainium/parse.c"])
        self.assertEqual(done.returncode, 0, f"{done.stderr}{done.stdout}")

    def test_the_prefs_helper_compiles_against_the_stub(self):
        done = self.compile_c(
            ["obtainium/prefs/obtainium-prefs.c"],
            cflags=("-DOBTAINIUM_ANDROID=1",),
            include=(
                "obtainium/prefs",
                str(ROOT / "modules/apps/tests/stub"),
            ),
        )
        self.assertEqual(done.returncode, 0, f"{done.stderr}{done.stdout}")

    def test_the_recorded_abi_of_a_fresh_destination_is_empty(self):
        self.assertEqual(apps.recorded_abi(self.dest), "")

    def test_the_recorded_abi_answers_empty_on_a_foreign_lock(self):
        # An unreadable JSON: no record, and the apply itself fails loud.
        self.dest.mkdir()
        (self.dest / apps.LOCK).write_text("{ not json", encoding="utf-8")
        self.assertEqual(apps.recorded_abi(self.dest), "")

    def test_the_recorded_abi_answers_empty_for_a_non_string(self):
        # A number where the abi belongs: not a record (and the apply reading
        # the lock refuses it loud, its own refusal test).
        self.dest.mkdir()
        (self.dest / apps.LOCK).write_text(
            json.dumps(
                {"abi": 3, "sources": [], "apps": [], "shizuku": False, "records": []}
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(apps.recorded_abi(self.dest), "")
        with self.assertRaises(apps.AppsError):
            apps.apply(self.dest, "", "arm64-v8a")

    def test_the_merge_helper_compiles_standalone(self):
        done = self.compile_c(
            ["obtainium/prefs/prefs-merge.c", "obtainium/prefs/obtainium-prefs.c"],
            cflags=("-DOBTAINIUM_ANDROID=1",),
            include=("obtainium/prefs", str(ROOT / "modules/apps/tests/stub")),
        )
        self.assertEqual(done.returncode, 0, f"{done.stderr}{done.stdout}")
