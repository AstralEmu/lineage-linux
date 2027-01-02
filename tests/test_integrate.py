# SPDX-License-Identifier: Apache-2.0
"""The integration of the Linux sources into a tree: what apply writes, what verify
refuses, what check-output reads in a build, and how flash drives adb."""

import contextlib
import importlib.util
import io
import json
import os
import runpy
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from fake_adb import FAKE_ADB

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("integrate", TOOLS / "integrate.py")
assert SPEC is not None and SPEC.loader is not None
integrate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(integrate)

APP_BP = """java_library {
    name: "AppCore",
    srcs: ["src/**/*.kt"],
}

android_app {
    name: "App",
    platform_apis: true,
    system_ext_specific: true,
    privileged: true,
    static_libs: ["AppCore"],
}
"""

DAEMON_BP = """android_app {
    name: "Terminal",
    system_ext_specific: true,
    privileged: true,
}
"""

CONTAINERD_BP = """cc_binary {
    name: "daemon",
    system_ext_specific: true,
    srcs: ["src/*.c"],
    init_rc: ["daemon.rc"],
}
"""


def git(*args, cwd):
    done = subprocess.run(
        ["git", *args], check=False, cwd=str(cwd), capture_output=True, text=True
    )
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


class Fixture(unittest.TestCase):
    """A tree with two sources, the board and kernel files, and one patch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := \\\n    $(LOCAL_DIR)/aosp_board.mk\n",
            encoding="utf-8",
        )
        (device / "aosp_board.mk").write_text(
            "# device product of a ROM that does not inherit vendor/extra\n"
            "$(call inherit-product, device/vendor/board/device.mk)\n",
            encoding="utf-8",
        )
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text(
            "# an overlay of another repository\n", encoding="utf-8"
        )
        (extra / "BoardConfigExtra.mk").write_text(
            "# another board line\nTARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )

        app = self.source("apps/App", APP_BP, {"README.md": "app\n"})
        daemon = self.source("apps/Daemon", DAEMON_BP, {"README.md": "daemon\n"})
        (self.tree / "apps/Daemon/containerd").mkdir()
        (self.tree / "apps/Daemon/containerd/Android.bp").write_text(
            CONTAINERD_BP, encoding="utf-8"
        )
        (self.tree / "apps/Daemon/containerd/sepolicy/private").mkdir(parents=True)
        (
            self.tree / "apps/Daemon/containerd/sepolicy/private/file_contexts"
        ).write_text("x\n", encoding="utf-8")
        self.contract = {
            "App": {
                "url": "https://example.invalid/owner/app",
                "commit": app,
                "path": "apps/App",
            },
            "Daemon": {
                "url": "https://example.invalid/owner/daemon",
                "commit": daemon,
                "path": "apps/Daemon",
            },
        }
        self.contract_path = self.tmp / "contract.json"
        self.contract_path.write_text(
            json.dumps({"sources": self.contract}), encoding="utf-8"
        )
        self.patches = self.tmp / "patches"
        patch = self.patches / "App/0001-app-readme.patch"
        patch.parent.mkdir(parents=True)
        readme = self.tree / "apps/App/README.md"
        readme.write_text("app\npatched\n", encoding="utf-8")
        git("diff", f"--output={patch}", "--", "README.md", cwd=self.tree / "apps/App")
        git("checkout", "--", "README.md", cwd=self.tree / "apps/App")

    def source(self, path, bp, files):
        """A git checkout of a project at a known commit inside the tree."""
        dest = self.tree / path
        dest.mkdir(parents=True)
        (dest / "Android.bp").write_text(bp, encoding="utf-8")
        for name, text in files.items():
            (dest / name).write_text(text, encoding="utf-8")
        git("init", "-q", ".", cwd=dest)
        git("add", "-A", cwd=dest)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
            cwd=dest,
        )
        return git("rev-parse", "HEAD", cwd=dest)

    def call(self, *args):
        """Run a command; flash takes neither a contract nor a patch directory."""
        extra = (
            []
            if args and args[0] == "flash"
            else ["--contract", str(self.contract_path), "--patches", str(self.patches)]
        )
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = integrate.main([*args, *extra])
        return code, out.getvalue(), err.getvalue()

    def apply(self):
        return self.call(
            "apply", str(self.tree), "--source", "App", "--source", "Daemon"
        )

    def verify(self):
        return self.call(
            "verify", str(self.tree), "--source", "App", "--source", "Daemon"
        )


class ModuleTest(unittest.TestCase):
    def test_blocks_props_and_nested_lists(self):
        modules = integrate.soong_modules(APP_BP + CONTAINERD_BP)
        self.assertEqual(
            [(m["kind"], m["name"]) for m in modules],
            [
                ("java_library", "AppCore"),
                ("android_app", "App"),
                ("cc_binary", "daemon"),
            ],
        )
        self.assertEqual(modules[1]["props"]["system_ext_specific"], "true")
        self.assertEqual(modules[2]["props"]["init_rc"], '["daemon.rc"]')

    def test_a_module_without_a_name_is_not_a_module(self):
        self.assertEqual(
            integrate.soong_modules('filegroup {\n    srcs: ["a"],\n}\n'), []
        )

    def test_installed_paths_come_from_the_partition_properties(self):
        packages, paths = integrate.installed(
            integrate.soong_modules(APP_BP + CONTAINERD_BP)
        )
        self.assertEqual(packages, ["App", "daemon"])
        self.assertEqual(
            paths,
            [
                "system_ext/priv-app/App/App.apk",
                "system_ext/bin/daemon",
                "system_ext/etc/init/daemon.rc",
            ],
        )

    def test_a_module_outside_system_ext_is_refused(self):
        text = APP_BP.replace("    system_ext_specific: true,\n", "")
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.installed(integrate.soong_modules(text))
        self.assertIn("system_ext_specific", str(caught.exception))

    def test_an_unprivileged_app_is_refused(self):
        text = APP_BP.replace("    privileged: true,\n", "")
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.installed(integrate.soong_modules(text))
        self.assertIn("privileged", str(caught.exception))

    def test_sources_without_a_package_are_refused(self):
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.installed(
                integrate.soong_modules('filegroup {\n    name: "f",\n}\n')
            )
        self.assertIn("no app or daemon", str(caught.exception))

    def test_a_binary_without_an_init_service_is_not_installed(self):
        text = CONTAINERD_BP.replace('    init_rc: ["daemon.rc"],\n', "")
        packages, paths = integrate.installed(integrate.soong_modules(APP_BP + text))
        self.assertEqual(packages, ["App"])
        self.assertEqual(paths, ["system_ext/priv-app/App/App.apk"])

    def test_nested_soong_blocks_keep_out_of_properties(self):
        text = (
            'cc_binary {\n    name: "daemon",\n    arch: {\n'
            '        arm64: {\n            srcs: ["a.c"],\n        },\n    },\n}\n'
        )
        modules = integrate.soong_modules(text)
        self.assertEqual([m["name"] for m in modules], ["daemon"])

    def test_the_git_helper_reports_a_failure(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(AssertionError) as caught:
            git("rev-parse", "--verify", "refs/heads/__no_such_ref__", cwd=tmp.name)
        self.assertIn("git rev-parse", str(caught.exception))

    def test_source_modules_refuses_a_source_without_path_blueprint_or_module(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.source_modules(tree, {"X": {"path": None}}, ["X"])
        self.assertIn("no path in the tree", str(caught.exception))
        (tree / "src/empty").mkdir(parents=True)
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.source_modules(tree, {"X": {"path": "src/empty"}}, ["X"])
        self.assertIn("no Android.bp", str(caught.exception))
        (tree / "src/blank").mkdir()
        (tree / "src/blank/Android.bp").write_text("# nothing here\n", encoding="utf-8")
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.source_modules(tree, {"X": {"path": "src/blank"}}, ["X"])
        self.assertIn("no module block", str(caught.exception))
        (tree / "src/bad").mkdir()
        (tree / "src/bad/Android.bp").symlink_to(tree / "missing-target")
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.source_modules(tree, {"X": {"path": "src/bad"}}, ["X"])
        self.assertIn("X:", str(caught.exception))

    def test_daemon_sepolicy_refuses_missing_and_multiple_policy_dirs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        module = {
            "kind": "cc_binary",
            "name": "daemon",
            "props": {"init_rc": ["daemon.rc"]},
            "file": tree / "src/Android.bp",
        }
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.daemon_sepolicy(tree, {}, ["X"], {"X": [module]})
        self.assertIn("sepolicy/private is missing", str(caught.exception))
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.daemon_sepolicy(tree, {}, [], {})
        self.assertIn("0 sepolicy/private directories", str(caught.exception))

    def test_a_platform_daemon_is_not_a_product_member(self):
        text = 'cc_binary {\n    name: "vold",\n    init_rc: ["vold.rc"],\n}\n'
        packages, paths = integrate.installed(integrate.soong_modules(text))
        self.assertEqual((packages, paths), ([], []))

    def test_a_system_ext_daemon_is_a_product_member(self):
        packages, _ = integrate.installed(integrate.soong_modules(CONTAINERD_BP))
        self.assertEqual(packages, ["daemon"])

    def test_a_tests_fixture_app_of_a_source_is_not_read(self):
        """An android_app below a tests/ directory of a source is a test fixture of
        the upstream project (the Launcher3 fork carries the Aardwolf dummy app,
        run 50957415691): source_modules does not read it, and the product never
        installs it."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        src = tree / "apps/Full"
        src.mkdir(parents=True)
        (src / "Android.bp").write_text(APP_BP, encoding="utf-8")
        fixture = src / "tests/multivalentTests/dummy_app"
        fixture.mkdir(parents=True)
        fixture.joinpath("Android.bp").write_text(
            "android_app {\n"
            '    name: "Aardwolf",\n'
            '    srcs: ["src/**/*.java"],\n'
            '    sdk_version: "current",\n'
            "}\n",
            encoding="utf-8",
        )
        found = integrate.source_modules(tree, {"App": {"path": "apps/Full"}}, ["App"])
        self.assertEqual([m["name"] for m in found["App"]], ["AppCore", "App"])
        packages, paths = integrate.installed(found["App"])
        self.assertEqual(packages, ["App"])
        self.assertEqual(paths, ["system_ext/priv-app/App/App.apk"])

    def test_excluded_modules_of_a_source_are_not_installed(self):
        """The Launcher3 fork declares Launcher3Go and Launcher3QuickStepGo next to the
        regular launcher; both Go apps override Launcher3QuickStep, so installing every
        app of the source put the Go launcher, which has no fixed landscape grid, in the
        ROM (run 51101720757: HOME crash loop). The contract names the modules a source
        does not install: they are dropped by source_modules, whatever their kind."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        src = tree / "apps/Launcher"
        src.mkdir(parents=True)
        go = APP_BP.replace('"App"', '"AppGo"').replace(
            "    privileged: true,\n",
            '    privileged: true,\n    overrides: [\n        "App",\n    ],\n',
        )
        (src / "Android.bp").write_text(APP_BP + go, encoding="utf-8")
        contract = {"Launcher": {"path": "apps/Launcher"}}
        found = integrate.source_modules(tree, contract, ["Launcher"])
        self.assertEqual(integrate.installed(found["Launcher"])[0], ["App", "AppGo"])
        contract["Launcher"]["exclude_modules"] = ["AppGo"]
        found = integrate.source_modules(tree, contract, ["Launcher"])
        packages, paths = integrate.installed(found["Launcher"])
        self.assertEqual(packages, ["App"])
        self.assertEqual(paths, ["system_ext/priv-app/App/App.apk"])

    def test_product_modules_false_reads_no_blueprint(self):
        """frameworks/base is a platform project carried as patches: the contract
        declares product_modules false, no Android.bp of it is read and its modules
        never reach the product fragment. Without the flag the scan of a platform
        source would parse hundreds of unrelated blueprints (SystemUI and the other
        platform apps of frameworks/base) and fail the system_ext app rule."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        src = tree / "platform/base"
        src.mkdir(parents=True)
        (src / "Android.bp").write_text(
            'android_app {\n    name: "NotInstalled",\n}\n', encoding="utf-8"
        )
        contract = {"Base": {"path": "platform/base", "product_modules": False}}
        found = integrate.source_modules(tree, contract, ["Base"])
        self.assertEqual(found["Base"], [])

    def test_an_app_of_the_source_itself_keeps_the_partition_rule(self):
        """The fixture rule never covers the apps of the source at its root: the
        partition properties of a real app are still verified, with or without a
        fixture below tests/."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        src = tree / "apps/App"
        src.mkdir(parents=True)
        (src / "Android.bp").write_text(
            APP_BP.replace("    system_ext_specific: true,\n", ""), encoding="utf-8"
        )
        fixture = src / "tests/dummy"
        fixture.mkdir(parents=True)
        fixture.joinpath("Android.bp").write_text(
            'android_app {\n    name: "Fixture",\n}\n', encoding="utf-8"
        )
        found = integrate.source_modules(tree, {"App": {"path": "apps/App"}}, ["App"])
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.installed(found["App"])
        self.assertIn("system_ext_specific", str(caught.exception))


class ApplyTest(Fixture):
    def test_apply_writes_the_manifest_the_product_the_board_and_the_kernel(self):
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("App, Terminal, daemon", out)
        manifest = (self.tree / integrate.MANIFEST).read_text(encoding="utf-8")
        self.assertIn("tools/integrate.py", manifest)
        self.assertIn('path="apps/App"', manifest)
        self.assertIn('path="apps/Daemon"', manifest)
        product = (self.tree / integrate.PRODUCT).read_text(encoding="utf-8")
        self.assertIn("    App \\\n", product)
        self.assertIn("    daemon\n", product)
        self.assertIn(
            integrate.INHERIT,
            (self.tree / "vendor/extra/product.mk").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "device/vendor/board/aosp_board.mk",
            out,
            "apply reports the product makefile it wired",
        )
        product = (self.tree / "device/vendor/board/aosp_board.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "$(call inherit-product, device/vendor/board/device.mk)\n\n"
            + integrate.PRODUCT_BEGIN
            + "\n"
            + integrate.INHERIT_PRODUCT
            + "\n"
            + integrate.PRODUCT_END
            + "\n",
            product,
        )
        board = (self.tree / integrate.BOARD).read_text(encoding="utf-8")
        self.assertIn("TARGET_BOOTANIMATION := x", board)
        self.assertIn("TARGET_KERNEL_CONFIG += container.config", board)
        self.assertIn(
            "SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += apps/Daemon/containerd/sepolicy/private",
            board,
        )
        copy = self.tree / "kernel/k/arch/arm64/configs/container.config"
        self.assertEqual(copy.read_bytes(), integrate.FRAGMENT.read_bytes())
        self.assertIn(
            "patched", (self.tree / "apps/App/README.md").read_text(encoding="utf-8")
        )

    def test_apply_twice_changes_nothing(self):
        self.assertEqual(self.apply()[0], 0)
        before = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        code, _, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        after = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        self.assertEqual(before, after)

    def test_a_module_added_by_a_patch_is_installed_and_verified(self):
        # PcWaylandIcons is born from a patch of the PcWayland set: the product
        # packages must be read from the patched sources, not the pristine ones.
        (self.patches / "App/0002-app-extra-module.patch").write_text(
            "diff --git a/extra/Android.bp b/extra/Android.bp\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/extra/Android.bp\n"
            "@@ -0,0 +1,5 @@\n"
            "+android_app {\n"
            '+    name: "AppExtra",\n'
            "+    system_ext_specific: true,\n"
            "+    privileged: true,\n"
            "+}\n",
            encoding="utf-8",
        )
        code, _, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        product = (self.tree / integrate.PRODUCT).read_text(encoding="utf-8")
        self.assertIn("AppExtra", product)
        code, _, err = self.verify()
        self.assertEqual((code, err), (0, ""), err)

    def test_a_tree_without_repo_state_is_refused(self):
        (self.tree / ".repo").rmdir()
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("not a synced tree", err)

    def test_an_unknown_source_is_refused(self):
        code, _, err = self.call("apply", str(self.tree), "--source", "Nope")
        self.assertEqual(code, 2)
        self.assertIn("no source named Nope", err)

    def test_layout_problems_are_refused(self):
        (self.patches / "stray.patch").write_text("x\n", encoding="utf-8")
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("loose patch", err)

    def test_a_partially_applied_set_is_refused(self):
        (self.patches / "App" / "0002-new.patch").write_text(
            "diff --git a/NEW.txt b/NEW.txt\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/NEW.txt\n@@ -0,0 +1 @@\n+new\n",
            encoding="utf-8",
        )
        git(
            "apply",
            str(self.patches / "App" / "0001-app-readme.patch"),
            cwd=self.tree / "apps/App",
        )
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("1 of 2 patches applied", err)

    def test_a_dependent_second_patch_applies_verifies_and_is_idempotent(self):
        # 0002 adds a line after the one 0001 writes: alone it cannot apply to base.
        dest = self.tree / "apps/App"
        readme = dest / "README.md"
        (self.patches / "App/0002-app-more.patch").write_text(
            "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1,2 +1,3 @@\n app\n patched\n+more\n",
            encoding="utf-8",
        )
        code, _, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertEqual(readme.read_text(encoding="utf-8"), "app\npatched\nmore\n")
        code, _, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        code, _, err = self.verify()
        self.assertEqual((code, err), (0, ""), err)

    def test_apply_without_a_kernel_fragment_skips_the_kernel(self):
        missing = self.tmp / "no-fragment.config"
        with mock.patch.object(integrate, "FRAGMENT", missing):
            code, _, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        board = (self.tree / integrate.BOARD).read_text(encoding="utf-8")
        self.assertNotIn("TARGET_KERNEL_CONFIG", board)
        copy = self.tree / "kernel/k/arch/arm64/configs/container.config"
        self.assertFalse(copy.exists())

    def test_the_cli_entry_point_runs_main(self):
        self.assertEqual(self.apply()[0], 0)
        argv = [
            "integrate.py",
            "verify",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
            "--contract",
            str(self.contract_path),
            "--patches",
            str(self.patches),
        ]
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(TOOLS / "integrate.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0, err.getvalue())
        self.assertIn("matches this repository", out.getvalue())

    def test_an_asset_option_on_a_source_module_is_refused(self):
        """Only asset modules accept the caller's asset options."""
        code, _, err = self.call(
            "apply",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
            "--bootanimation",
            "not-a-file",
        )
        self.assertEqual(code, 2)
        self.assertIn("takes no caller asset options", err)


class VerifyTest(Fixture):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.apply()[0], 0)

    def test_a_matching_tree_has_no_problem(self):
        code, out, err = self.verify()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_a_stale_product_fragment_is_reported(self):
        (self.tree / integrate.PRODUCT).write_text(
            "PRODUCT_PACKAGES += App\n", encoding="utf-8"
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("does not match the modules", err)

    def test_a_missing_board_block_is_reported(self):
        (self.tree / integrate.BOARD).write_text("# nothing\n", encoding="utf-8")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("block is missing", err)

    def test_a_stale_kernel_fragment_is_reported(self):
        copy = self.tree / "kernel/k/arch/arm64/configs/container.config"
        copy.write_text("# CONFIG_USER_NS is not set\n", encoding="utf-8")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("not the fragment of this repository", err)

    def test_a_partially_applied_dependent_set_is_reported(self):
        (self.patches / "App/0002-app-more.patch").write_text(
            "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1,2 +1,3 @@\n app\n patched\n+more\n",
            encoding="utf-8",
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("1 of 2 patches applied: restore and apply", err)

    def test_an_unapplied_patch_is_reported(self):
        git("checkout", "--", "README.md", cwd=self.tree / "apps/App")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("0001-app-readme.patch is not applied", err)

    def test_a_checkout_off_its_pin_is_reported(self):
        dest = self.tree / "apps/App"
        (dest / "README.md").write_text("moved\n", encoding="utf-8")
        git("add", "-A", cwd=dest)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "moved",
            cwd=dest,
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("not at the pin", err)

    def test_a_stale_manifest_is_reported(self):
        path = self.tree / integrate.MANIFEST
        path.write_text(
            path.read_text(encoding="utf-8") + "<!-- x -->\n", encoding="utf-8"
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("does not match the contract, re-run apply", err)

    def test_a_missing_manifest_is_reported(self):
        (self.tree / integrate.MANIFEST).unlink()
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn(f"{integrate.MANIFEST}: missing", err)

    def test_a_missing_product_fragment_is_reported(self):
        (self.tree / integrate.PRODUCT).unlink()
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn(f"{integrate.PRODUCT}: missing", err)

    def test_a_product_that_does_not_inherit_the_fragment_is_reported(self):
        (self.tree / integrate.EXTRA / "product.mk").write_text(
            "# no inherit\n", encoding="utf-8"
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("does not inherit", err)

    def test_a_missing_product_inheritance_file_is_reported(self):
        (self.tree / integrate.EXTRA / "product.mk").unlink()
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn(f"{integrate.EXTRA / 'product.mk'}: missing", err)

    def test_a_missing_board_file_is_reported(self):
        (self.tree / integrate.BOARD).unlink()
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn(f"{integrate.BOARD}: missing", err)
        self.assertIn("block is missing", err)

    def test_a_kernel_configuration_error_is_reported(self):
        shutil.rmtree(self.tree / "kernel/k/arch")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("0 arch/*/configs directories", err)

    def test_a_missing_daemon_policy_directory_is_reported(self):
        shutil.rmtree(self.tree / "apps/Daemon/containerd/sepolicy/private")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("sepolicy/private is missing", err)

    def test_a_source_that_is_not_a_git_checkout_is_reported(self):
        shutil.rmtree(self.tree / "apps/App/.git")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("git rev-parse HEAD", err)

    def test_a_tree_without_the_product_inherit_is_reported(self):
        product = self.tree / "device/vendor/board/aosp_board.mk"
        product.write_text(
            product.read_text(encoding="utf-8").split(integrate.PRODUCT_BEGIN)[0],
            encoding="utf-8",
        )
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("no makefile the product build reads includes", err)
        self.assertIn("device/vendor/board/aosp_board.mk", err)

    def test_a_change_no_patch_makes_is_reported(self):
        with (self.tree / "apps/App/Android.bp").open("a", encoding="utf-8") as handle:
            handle.write("// edited\n")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("carries a change that no patch of this repository makes", err)

    def test_verify_without_a_kernel_fragment_skips_kernel_checks(self):
        missing = self.tmp / "no-fragment.config"
        with mock.patch.object(integrate, "FRAGMENT", missing):
            code, _, err = self.verify()
        self.assertEqual((code, err), (0, ""), err)

    def test_a_removed_device_product_makefile_is_reported(self):
        shutil.rmtree(self.tree / "device/vendor/board")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("no device product makefile found", err)

    def test_verify_refuses_a_source_without_blueprint(self):
        shutil.rmtree(self.tree / "apps/App")
        code, _, err = self.verify()
        self.assertEqual(code, 1)
        self.assertIn("no Android.bp", err)


class BoardTest(unittest.TestCase):
    def test_the_block_replaces_itself_and_keeps_other_lines(self):
        first = integrate.board_text("# up\n", ["A := 1"])
        second = integrate.board_text(first, ["A := 2"])
        self.assertIn("# up", second)
        self.assertIn("A := 2", second)
        self.assertNotIn("A := 1", second)
        self.assertEqual(second.count(integrate.BEGIN), 1)

    def test_a_line_outside_the_block_is_refused(self):
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.board_text("A := 1\n", ["A := 1"])
        self.assertIn("already in the file", str(caught.exception))

    def test_an_empty_board_gets_the_block(self):
        self.assertEqual(
            integrate.board_text("", ["A := 1"]), integrate.board_block(["A := 1"])
        )


class ProductInheritTest(Fixture):
    def device_file(self):
        return self.tree / "device/vendor/board/aosp_board.mk"

    def test_a_non_lineage_rom_gets_the_inherit_block(self):
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn(
            "apply: product inherit added to device/vendor/board/aosp_board.mk", out
        )
        text = self.device_file().read_text(encoding="utf-8")
        self.assertIn(integrate.PRODUCT_BEGIN, text)
        self.assertIn(integrate.INHERIT_PRODUCT, text)
        self.assertTrue(text.endswith(integrate.PRODUCT_END + "\n"))
        code, _, err = self.verify()
        self.assertEqual((code, err), (0, ""), err)
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertNotIn("product inherit added", out)
        self.assertEqual(text, self.device_file().read_text(encoding="utf-8"))

    def test_a_lineage_tree_including_the_file_keeps_its_device_makefile_untouched(
        self,
    ):
        lineage = self.tree / "vendor/lineage/config"
        lineage.mkdir(parents=True)
        (lineage / "common.mk").write_text(
            "$(call inherit-product-if-exists, vendor/extra/product.mk)\n",
            encoding="utf-8",
        )
        before = self.device_file().read_bytes()
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertNotIn("product inherit added", out)
        self.assertEqual(before, self.device_file().read_bytes())
        self.assertEqual(self.verify()[0], 0)

    def test_a_device_makefile_that_already_inherits_is_untouched(self):
        original = "# mine\n$(call inherit-product, vendor/extra/product.mk)\n"
        self.device_file().write_text(original, encoding="utf-8")
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertNotIn("product inherit added", out)
        self.assertEqual(original, self.device_file().read_text(encoding="utf-8"))

    def test_a_commented_inherit_does_not_count(self):
        self.device_file().write_text(
            "# $(call inherit-product-if-exists, vendor/extra/product.mk)\n",
            encoding="utf-8",
        )
        code, out, err = self.apply()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("product inherit added", out)
        self.assertIn(
            integrate.INHERIT_PRODUCT + "\n",
            self.device_file().read_text(encoding="utf-8"),
        )

    def test_no_device_product_makefile_is_refused(self):
        shutil.rmtree(self.tree / "device/vendor/board")
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("no device product makefile found", err)
        self.assertIn("manually", err)

    def test_several_devices_need_the_device_argument(self):
        other = self.tree / "device/other/two"
        other.mkdir(parents=True)
        (other / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/two.mk\n", encoding="utf-8"
        )
        (other / "two.mk").write_text("PRODUCT_NAME := two\n", encoding="utf-8")
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("several devices", err)
        code, _, err = self.call(
            "apply",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
            "--device",
            "missing",
        )
        self.assertEqual(code, 2)
        self.assertIn("several devices", err)
        code, out, err = self.call(
            "apply",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
            "--device",
            "two",
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("device/other/two/two.mk", out)
        self.assertNotIn(
            integrate.PRODUCT_BEGIN, self.device_file().read_text(encoding="utf-8")
        )
        code, _, err = self.call(
            "verify",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
            "--device",
            "two",
        )
        self.assertEqual((code, err), (0, ""), err)

    def test_device_product_listing_edges_are_ignored(self):
        board = self.tree / "device/vendor/board"
        (board / "AndroidProducts.mk").write_text(
            "# $(LOCAL_DIR)/missing.mk\n"
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)//absolute.mk \\\n"
            "    $(LOCAL_DIR)/../escape.mk \\\n"
            "    $(LOCAL_DIR)/absent.mk \\\n"
            "    $(LOCAL_DIR)/aosp_board.mk $(LOCAL_DIR)/aosp_board.mk\n",
            encoding="utf-8",
        )
        self.assertEqual(
            integrate.device_product_makefiles(self.tree), [board / "aosp_board.mk"]
        )

    def test_a_missing_makefile_includes_nothing(self):
        self.assertFalse(integrate.makefile_includes(self.tree / "absent.mk"))

    def test_the_product_block_replaces_itself_and_handles_edges(self):
        block = (
            f"{integrate.PRODUCT_BEGIN}\n{integrate.INHERIT_PRODUCT}\n"
            f"{integrate.PRODUCT_END}\n"
        )
        self.assertEqual(integrate.product_inherit_text(""), block)
        self.assertEqual(integrate.product_inherit_text("A := 1"), "A := 1\n\n" + block)
        self.assertEqual(
            integrate.product_inherit_text("A := 1\n"), "A := 1\n\n" + block
        )
        old = (
            "A := 1\n"
            + integrate.PRODUCT_BEGIN
            + "\nold\n"
            + integrate.PRODUCT_END
            + "\nB := 2\n"
        )
        self.assertEqual(
            integrate.product_inherit_text(old), "A := 1\n" + block + "B := 2\n"
        )
        broken = "A := 1\n" + integrate.PRODUCT_BEGIN + "\nold\n"
        self.assertEqual(integrate.product_inherit_text(broken), "A := 1\n" + block)


class KernelConfigTest(unittest.TestCase):
    """The build architecture comes from the device board, not from the host."""

    def tree(self, boards, arches, configs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tree = Path(tmp.name)
        for name, text in boards.items():
            board = tree / "device" / name
            board.parent.mkdir(parents=True, exist_ok=True)
            board.write_text(text, encoding="utf-8")
        for arch in arches:
            (tree / "kernel/k/arch" / arch / "configs").mkdir(
                parents=True, exist_ok=True
            )
        for name in configs:
            target = tree / "kernel/k/arch/arm64/configs" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        return tree

    def test_the_arch_holding_every_named_kernel_config_is_chosen(self):
        tree = self.tree(
            {
                "vendor/board/BoardConfigCommon.mk": "TARGET_KERNEL_SOURCE := kernel/k\n"
                "TARGET_KERNEL_CONFIG := \\\n"
                "    gki_defconfig \\\n"
                "    vendor/extra.config\n"
            },
            ["arm64", "x86"],
            ["gki_defconfig", "vendor/extra.config"],
        )
        source, configs = integrate.kernel_configs(tree, {})
        self.assertEqual(
            (source, configs), ("kernel/k", tree / "kernel/k/arch/arm64/configs")
        )

    def test_an_arch_without_the_named_configs_is_refused(self):
        tree = self.tree(
            {
                "vendor/board/BoardConfigCommon.mk": "TARGET_KERNEL_SOURCE := kernel/k\nTARGET_KERNEL_CONFIG := gki_defconfig\n"
            },
            ["arm64"],
            [],
        )
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.kernel_configs(tree, {})
        self.assertIn("0 arch/*/configs directories", str(caught.exception))

    def test_two_kernel_sources_are_refused(self):
        tree = self.tree(
            {
                "vendor/one/BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/k\n",
                "vendor/two/BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/other\n",
            },
            ["arm64"],
            [],
        )
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.kernel_configs(tree, {})
        self.assertIn("2 kernel sources", str(caught.exception))

    def test_several_arches_without_named_configs_are_refused(self):
        tree = self.tree(
            {"vendor/board/BoardConfig.mk": "TARGET_KERNEL_SOURCE := kernel/k\n"},
            ["arm64", "x86"],
            [],
        )
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.kernel_configs(tree, {})
        self.assertIn("2 arch/*/configs directories", str(caught.exception))


class CheckOutputTest(Fixture):
    def setUp(self):
        super().setUp()
        self.out = self.tmp / "out"
        for path in (
            "system_ext/bin/daemon",
            "system_ext/etc/init/daemon.rc",
            "system_ext/priv-app/App/App.apk",
            "system_ext/priv-app/Terminal/Terminal.apk",
        ):
            target = self.out / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x", encoding="utf-8")
        config = self.out / "obj/KERNEL_OBJ/.config"
        config.parent.mkdir(parents=True)
        config.write_text(
            "".join(f"{o}=y\n" for o in integrate.kernel_config.REQUIRED)
            + "# CONFIG_BTRFS_FS is not set\n",
            encoding="utf-8",
        )

    def check(self):
        return self.call(
            "check-output",
            str(self.out),
            "--tree",
            str(self.tree),
            "--source",
            "App",
            "--source",
            "Daemon",
        )

    def test_a_complete_build_passes(self):
        code, out, err = self.check()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_a_missing_installed_file_is_reported(self):
        (self.out / "system_ext/priv-app/App/App.apk").unlink()
        code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("system_ext/priv-app/App/App.apk: missing from the build", err)

    def test_a_kernel_without_the_fragment_is_reported(self):
        config = self.out / "obj/KERNEL_OBJ/.config"
        config.write_text(
            config.read_text(encoding="utf-8").replace("CONFIG_USER_NS=y\n", ""),
            encoding="utf-8",
        )
        code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("CONFIG_USER_NS is not built in", err)

    def test_no_product_output_is_reported(self):
        code, _, err = self.call(
            "check-output",
            str(self.tmp / "absent"),
            "--tree",
            str(self.tree),
            "--source",
            "App",
        )
        self.assertEqual(code, 2)
        self.assertIn("no such product output directory", err)

    def test_a_source_without_blueprint_is_reported(self):
        shutil.rmtree(self.tree / "apps/App")
        code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no Android.bp", err)

    def test_a_build_without_kernel_configuration_is_reported(self):
        (self.out / "obj/KERNEL_OBJ/.config").unlink()
        code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("no kernel configuration in the build", err)

    def test_check_output_without_a_kernel_fragment_skips_the_kernel(self):
        missing = self.tmp / "no-fragment.config"
        with mock.patch.object(integrate, "FRAGMENT", missing):
            code, out, err = self.check()
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_the_checked_options_come_from_the_fragment_of_the_tree(self):
        fragment = self.tmp / "other.config"
        fragment.write_text("CONFIG_BTRFS_FS=y\n", encoding="utf-8")
        with mock.patch.object(integrate, "FRAGMENT", fragment):
            code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("CONFIG_BTRFS_FS is not built in", err)


class FlashTest(Fixture):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "adb.log"
        adb = self.bin / "adb"
        adb.write_text(FAKE_ADB, encoding="utf-8")
        adb.chmod(adb.stat().st_mode | stat.S_IXUSR)
        self.addCleanup(os.environ.__setitem__, "PATH", os.environ["PATH"])
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        self.addCleanup(os.environ.pop, "ADB_STATE", None)
        os.environ["ADB_LOG"] = str(self.log)
        self.addCleanup(os.environ.pop, "ADB_LOG", None)

    def rom(self, date="20261219"):
        rom = self.tmp / f"lineage-24.0-{date}-UNOFFICIAL-odin2thor.zip"
        rom.write_text("x", encoding="utf-8")
        return rom

    def test_a_zip_that_is_not_a_rom_is_refused(self):
        other = self.tmp / "notes.zip"
        other.write_text("x", encoding="utf-8")
        code, _, err = self.call("flash", str(other), "--serial", "S")
        self.assertEqual(code, 2)
        self.assertIn("not a ROM zip", err)

    def test_the_device_must_be_in_sideload_mode(self):
        os.environ["ADB_STATE"] = "device"
        code, _, err = self.call("flash", str(self.rom()), "--serial", "S")
        self.assertEqual(code, 2)
        self.assertIn("not sideload", err)

    def test_the_zip_is_sideloaded_onto_the_serial(self):
        rom = self.rom()
        code, out, err = self.call("flash", str(rom), "--serial", "S")
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("reboot it yourself", out)
        self.assertEqual(
            self.log.read_text(encoding="utf-8").splitlines(),
            ["-s S get-state", f"-s S sideload {rom}"],
        )

    def test_an_adb_failure_is_reported(self):
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.adb("S", "fail", capture=True)
        self.assertIn("exit 1", str(caught.exception))

    def test_a_missing_zip_is_refused(self):
        code, _, err = self.call("flash", str(self.tmp / "absent.zip"), "--serial", "S")
        self.assertEqual(code, 2)
        self.assertIn("no such file", err)


UPSTREAM_UI = (
    '#include "ui.h"\n'
    "void ScreenRecoveryUI::DrawHeader() {\n"
    "  SetColor(UIElement::HEADER);\n"
    "}\n"
    "void ScreenRecoveryUI::SetColor(UIElement e) const {\n"
    "  switch (e) {\n"
    "    case UIElement::HEADER:\n"
    "      if (fastbootd_logo_enabled_)\n"
    "        gr_color(0xfd, 0xd8, 0x35, 255);\n"
    "      else\n"
    "        gr_color(0xf8, 0x90, 0xff, 255);\n"
    "      break;\n"
    "    case UIElement::MENU:\n"
    "      gr_color(0xd8, 0xd8, 0xd8, 255);\n"
    "      break;\n"
    "    case UIElement::MENU_BG:\n"
    "      if (fastbootd_logo_enabled_)\n"
    "        gr_color(0xe6 * 0.20, 0x51 * 0.20, 0x00 * 0.20, 255);\n"
    "      else\n"
    "        gr_color(0x7c * 0.20, 0x4d * 0.20, 0xff * 0.20, 255);\n"
    "      break;\n"
    "    case UIElement::MENU_SEL_BG:\n"
    "    case UIElement::SCROLLBAR:\n"
    "      if (fastbootd_logo_enabled_)\n"
    "        gr_color(0xe6, 0x51, 0x00, 255);\n"
    "      else\n"
    "        gr_color(0x7c, 0x4d, 0xff, 255);\n"
    "      break;\n"
    "    case UIElement::TEXT_FILL:\n"
    "      gr_color(0, 0, 0, 160);\n"
    "      break;\n"
    "    default:\n"
    "      gr_color(255, 255, 255, 255);\n"
    "      break;\n"
    "  }\n"
    "}\n"
    "void other() {}\n"
)


def png(palette):
    """A one-pixel palette PNG of the given colours, like the recovery art."""

    def chunk(kind, body):
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    return (
        b"\\x89PNG\\r\\n\\x1a\\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0))
        + chunk(b"PLTE", bytes(palette))
        + chunk(b"IDAT", zlib.compress(b"\\x00\\x00"))
        + chunk(b"IEND", b"")
    )


class AssetModuleTest(Fixture):
    """An asset module (no sources): the options of the caller make its files."""

    def setUp(self):
        super().setUp()
        self.modules_contract = self.tmp / "modules-contract.json"
        self.modules_contract.write_text(
            json.dumps(
                {
                    "sources": self.contract,
                    "modules": [
                        {
                            "name": "branding",
                            "description": "the caller's own branding",
                            "sources": [],
                            "files": ["modules/branding/README.md"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (self.tmp / "modules/branding").mkdir(parents=True)
        (self.tmp / "modules/branding/README.md").write_text(
            "# branding\n", encoding="utf-8"
        )
        self.ui = self.tree / "bootable/recovery/recovery_ui/screen_ui.cpp"
        self.ui.parent.mkdir(parents=True)
        self.ui.write_text(UPSTREAM_UI, encoding="utf-8")
        self.image = self.tree / "bootable/recovery/res-mdpi/images/logo_image.png"
        self.image.parent.mkdir(parents=True)
        self.image.write_bytes(png((0x7C, 0x4D, 0xFF)))
        recovery = self.tree / "bootable/recovery"
        git("init", "-q", ".", cwd=recovery)
        git("add", "-A", cwd=recovery)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
            cwd=recovery,
        )
        self.anim = self.tmp / "bootanimation.zip"
        with zipfile.ZipFile(self.anim, "w") as archive:
            archive.writestr("desc.txt", "1920 1080 30\np 0 0 part0\n")
            archive.writestr("part0/0000.png", "frame")
        self.art = self.tmp / "art/res-mdpi"
        self.art.mkdir(parents=True)
        (self.art / "logo_image.png").write_bytes(png((0x3D, 0x56, 0xC4)))

    def call_module(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = integrate.main([*args, "--contract", str(self.modules_contract)])
        return code, out.getvalue(), err.getvalue()

    def brand(self, *options):
        return self.call_module(
            "apply", str(self.tree), "--module", "branding", *options
        )

    def check(self, *options):
        return self.call_module(
            "verify", str(self.tree), "--module", "branding", *options
        )

    def commit_recovery(self, message):
        """The recovery state as the checkout itself: reset_recovery cannot undo it."""
        bare = self.tree / "bootable/recovery"
        git("add", "-A", cwd=bare)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            message,
            cwd=bare,
        )

    def all_options(self):
        return (
            "--bootanimation",
            str(self.anim),
            "--recovery-images",
            str(self.art.parent),
            "--recovery-colors",
            "HEADER=#f2d974, MENU_SEL_BG=#3d56c4, TEXT_FILL=#141c45",
        )

    def test_apply_installs_the_options_and_verifies(self):
        code, out, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        self.assertIn("(assets)", out)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("written by tools/integrate.py, re-run it instead", board)
        self.assertNotIn("vendor/extra/branding/product.mk", board)
        self.assertIn(
            "TARGET_BOOTANIMATION := vendor/extra/branding/bootanimation.zip",
            board,
        )
        anim = self.tree / "vendor/extra/branding/bootanimation.zip"
        self.assertEqual(anim.read_bytes(), self.anim.read_bytes())
        text = self.ui.read_text(encoding="utf-8")
        self.assertIn("gr_color(0xf2, 0xd9, 0x74, 255)", text)
        self.assertIn("gr_color(0x3d, 0x56, 0xc4, 255)", text)
        self.assertIn("gr_color(0x14, 0x1c, 0x45, 160)", text)
        self.assertIn("gr_color(0xfd, 0xd8, 0x35, 255)", text)
        self.assertIn("gr_color(0xd8, 0xd8, 0xd8, 255)", text)
        self.assertEqual(text.count("0x3d, 0x56, 0xc4"), 1)
        picture = self.tree / "bootable/recovery/res-mdpi/images/logo_image.png"
        self.assertEqual(
            picture.read_bytes(), (self.art / "logo_image.png").read_bytes()
        )
        code, _, err = self.check(*self.all_options())
        self.assertEqual(code, 0, err)
        code, _, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        self.assertEqual(self.ui.read_text(encoding="utf-8"), text)

    def test_apply_without_the_options_restores_the_upstream_files(self):
        code, _, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        self.assertFalse(
            (self.tree / "vendor/extra/branding/bootanimation.zip").exists()
        )
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("branding", board)
        self.assertNotIn("TARGET_BOOTANIMATION := vendor/extra/branding", board)
        self.assertEqual(self.ui.read_text(encoding="utf-8"), UPSTREAM_UI)
        self.assertEqual(self.image.read_bytes(), png((0x7C, 0x4D, 0xFF)))
        code, _, err = self.check()
        self.assertEqual(code, 0, err)

    def test_verify_reports_the_stale_assets(self):
        code, _, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        board = self.tree / "vendor/extra/BoardConfigExtra.mk"
        board.write_text(
            board.read_text(encoding="utf-8").replace(
                "TARGET_BOOTANIMATION := vendor/extra/branding/bootanimation.zip\n",
                "",
            ),
            encoding="utf-8",
        )
        self.image.write_bytes(png((0, 0, 0)))
        code, _, err = self.check(*self.all_options())
        self.assertEqual(code, 1)
        self.assertIn("does not set", err)
        self.assertIn("does not carry the given picture", err)
        code, _, err = self.check(*self.all_options())
        self.assertEqual(code, 1)
        (self.tree / "vendor/extra/branding/bootanimation.zip").unlink()
        code, _, err = self.check(*self.all_options())
        self.assertEqual(code, 1)
        self.assertIn("No such file or directory", err)

    def test_verify_reports_assets_with_no_option_given(self):
        code, _, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        code, _, err = self.check()
        self.assertEqual(code, 1)
        for phrase in (
            "still sets",
            "is still in the tree",
            "carries a colour change",
            "carries a picture change",
        ):
            self.assertIn(phrase, err)

    def test_verify_reports_the_upstream_colours_before_apply(self):
        code, _, err = self.check("--recovery-colors", "HEADER=#f2d974")
        self.assertEqual(code, 1)
        self.assertIn("is (248, 144, 255), not the colour given", err)
        code, _, err = self.check("--recovery-colors", "MENU_BG=#141c45")
        self.assertEqual(code, 1)
        self.assertIn("holds no plain colour", err)
        code, _, err = self.check("--recovery-colors", "NOTHERE=#111111")
        self.assertEqual(code, 1)
        self.assertIn("no case for NOTHERE", err)

    def test_a_boot_animation_that_is_not_a_zip_is_refused(self):
        other = self.tmp / "plain.txt"
        other.write_text("text\n", encoding="utf-8")
        code, _, err = self.brand("--bootanimation", str(other))
        self.assertEqual(code, 2)
        self.assertIn("not a boot animation", err)
        code, _, err = self.brand("--bootanimation", str(self.tmp / "absent.zip"))
        self.assertEqual(code, 2)
        self.assertIn("no boot animation file", err)

    def test_a_zip_without_desc_is_refused(self):
        bare = self.tmp / "bare.zip"
        with zipfile.ZipFile(bare, "w") as archive:
            archive.writestr("frame.png", "frame")
        code, _, err = self.brand("--bootanimation", str(bare))
        self.assertEqual(code, 2)
        self.assertIn("no desc.txt", err)

    def test_a_bad_colour_pair_is_refused(self):
        for colours in ("HEADER", "HEADER=#111", "header=#111111"):
            code, _, err = self.brand("--recovery-colors", colours)
            self.assertEqual(code, 2, colours)
            self.assertIn("not NAME=RRGGBB", err)
        code, _, err = self.brand("--recovery-colors", " ")
        self.assertEqual(code, 2)
        self.assertIn("no NAME=RRGGBB pair", err)

    def test_a_colour_outside_the_switch_is_refused(self):
        code, _, err = self.brand("--recovery-colors", "NOTHERE=#111111")
        self.assertEqual(code, 2)
        self.assertIn("no case for NOTHERE (cases: ", err)

    def test_a_moved_recovery_is_refused(self):
        self.ui.write_text("plain\n", encoding="utf-8")
        self.commit_recovery("moved")
        code, _, err = self.brand("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 2)
        self.assertIn("no SetColor(UIElement", err)

    def test_a_case_without_a_break_or_a_colour_is_refused(self):
        self.ui.write_text(
            "void ScreenRecoveryUI::SetColor(UIElement e) const {\n"
            "  switch (e) {\n"
            "    case UIElement::HEADER:\n"
            "      break;\n"
            "    case UIElement::MENU:\n"
            "      LOG(INFO);\n"
            "      break;\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        self.commit_recovery("no-colour")
        code, _, err = self.brand("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 2)
        self.assertIn("no gr_color( in the case HEADER", err)
        code, _, err = self.brand("--recovery-colors", "MENU=#202020")
        self.assertEqual(code, 2)
        self.assertIn("no gr_color( in the case MENU", err)

    def test_a_case_without_a_break_is_refused(self):
        self.ui.write_text(
            "void ScreenRecoveryUI::SetColor(UIElement e) const {\n"
            "  switch (e) {\n"
            "    case UIElement::HEADER:\n"
            "      gr_color(0, 0, 0, 255);\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        self.commit_recovery("no-break")
        code, _, err = self.brand("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 2)
        self.assertIn("has no break;", err)

    def test_the_missing_pictures_are_refused(self):
        art = self.tmp / "art2/res-mdpi"
        art.mkdir(parents=True)
        (art / "unknown.png").write_bytes(png((0, 0, 0)))
        code, _, err = self.brand(
            "--recovery-images",
            str(art.parent),
            "--recovery-colors",
            "HEADER=#111111",
        )
        self.assertEqual(code, 2)
        self.assertIn("no longer has", err)
        empty = self.tmp / "art3"
        empty.mkdir()
        code, _, err = self.brand("--recovery-images", str(empty))
        self.assertEqual(code, 2)
        self.assertIn("no recovery picture", err)
        code, _, err = self.brand("--recovery-images", str(self.tmp / "absent"))
        self.assertEqual(code, 2)
        self.assertIn("no recovery picture directory", err)

    def test_a_recovery_not_in_the_tree_is_refused(self):
        shutil.rmtree(self.tree / "bootable")
        code, _, err = self.brand("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 2)
        self.assertIn("is missing from the tree: the sync did not complete", err)
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        code, _, err = self.check("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 1)
        self.assertIn("is missing from the tree", err)
        code, _, err = self.check()
        self.assertEqual(code, 0, err)

    def test_a_bare_recovery_is_left_alone(self):
        bare = self.tree / "bootable/recovery"
        # the recovery keeps only its checkout: nothing of ours to restore or check
        self.ui.unlink()
        shutil.rmtree(self.tree / "bootable/recovery/res-mdpi")
        git("add", "-A", cwd=bare)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "moved",
            cwd=bare,
        )
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        code, _, err = self.check()
        self.assertEqual(code, 0, err)

    def test_check_output_needs_no_source(self):
        (self.tmp / "out").mkdir()
        code, _out, err = self.call_module(
            "check-output",
            str(self.tmp / "out"),
            "--tree",
            str(self.tree),
            "--module",
            "branding",
        )
        self.assertEqual(code, 0, err)

    def test_verify_reports_a_missing_board_and_a_different_animation(self):
        code, _out, err = self.brand(*self.all_options())
        self.assertEqual(code, 0, err)
        (self.tree / "vendor/extra/branding/bootanimation.zip").write_bytes(b"other")
        (self.tree / "vendor/extra/BoardConfigExtra.mk").unlink()
        code, _out, err = self.check(*self.all_options())
        self.assertEqual(code, 1)
        self.assertIn("BoardConfigExtra.mk: missing", err)
        self.assertIn("does not carry the given boot animation", err)

    def test_verify_reports_unusable_pictures(self):
        code, _out, err = self.check("--recovery-images", str(self.tmp / "absent"))
        self.assertEqual(code, 1)
        self.assertIn("no recovery picture directory", err)
        (self.art / "unknown.png").write_bytes(png((0, 0, 0)))
        code, _out, err = self.check("--recovery-images", str(self.art.parent))
        self.assertEqual(code, 1)
        self.assertIn("unknown.png", err)

    def test_a_recovery_without_its_ui_file_is_refused(self):
        self.ui.unlink()
        self.commit_recovery("no-ui")
        code, _out, err = self.brand("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 2)
        self.assertIn("screen_ui.cpp", err)
        code, _out, err = self.check("--recovery-colors", "HEADER=#111111")
        self.assertEqual(code, 1)
        self.assertIn("screen_ui.cpp", err)

    def test_a_broken_checkout_is_refused(self):
        (self.tree / "bootable/recovery/.git/HEAD").write_text(
            "garbage\n", encoding="utf-8"
        )
        code, _out, err = self.brand()
        self.assertEqual(code, 2)
        self.assertIn("git checkout in", err)

    def test_the_upstream_colour_leaves_the_file_as_it_is(self):
        code, _out, err = self.brand("--recovery-colors", "HEADER=#f890ff")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.ui.read_text(encoding="utf-8"), UPSTREAM_UI)

    def test_verify_reports_a_case_without_a_colour(self):
        self.ui.write_text(
            "void ScreenRecoveryUI::SetColor(UIElement e) const {\n"
            "    case UIElement::MENU:\n"
            "      break;\n",
            encoding="utf-8",
        )
        self.commit_recovery("unterminated")
        code, _out, err = self.check("--recovery-colors", "MENU=#111111")
        self.assertEqual(code, 1)
        self.assertIn("no gr_color( in the case MENU", err)

    def test_a_broken_git_status_is_reported(self):
        head = self.tree / "bootable/recovery/.git/HEAD"
        head.write_text("garbage\n", encoding="utf-8")
        code, _, err = self.check()
        self.assertEqual(code, 1)
        self.assertIn("cannot read the tree status", err)


class DiagnosticPatchesTest(AssetModuleTest):
    """The diagnostics asset option: the caller's patches to the wizard."""

    def diagnose(self, *options):
        return self.brand("--diagnostics", *options)

    def build_diag(self, wizard_body="step\n", vendor_body="true\n"):
        wizard = self.tree / "packages/apps/SetupWizard"
        (wizard / "app").mkdir(parents=True, exist_ok=True)
        (wizard / "app/script.xml").write_text(wizard_body, encoding="utf-8")
        vendor = self.tree / "vendor/lineage/sdk"
        vendor.mkdir(parents=True, exist_ok=True)
        (vendor / "defaults.txt").write_text(vendor_body, encoding="utf-8")
        for repository in (wizard, self.tree / "vendor/lineage"):
            git("init", "-q", ".", cwd=repository)
            git("add", "-A", cwd=repository)
            git(
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-qm",
                "base",
                cwd=repository,
            )
        root = self.tmp / "diag"
        (root / "packages/apps/SetupWizard").mkdir(parents=True)
        (root / "packages/apps/SetupWizard/remove-step.patch").write_text(
            "--- a/app/script.xml\n+++ b/app/script.xml\n@@ -1 +1 @@\n-step\n+gone\n",
            encoding="utf-8",
        )
        (root / "vendor/lineage").mkdir(parents=True)
        (root / "vendor/lineage/defaults.patch").write_text(
            "--- a/sdk/defaults.txt\n+++ b/sdk/defaults.txt\n@@ -1 +1 @@\n"
            "-true\n+false\n",
            encoding="utf-8",
        )
        return root

    def test_the_diagnostics_patches_apply_their_state_and_go_back(self):
        root = self.build_diag()
        code, _out, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        wizard = self.tree / "packages/apps/SetupWizard/app/script.xml"
        vendor = self.tree / "vendor/lineage/sdk/defaults.txt"
        self.assertEqual(wizard.read_text(encoding="utf-8"), "gone\n")
        self.assertEqual(vendor.read_text(encoding="utf-8"), "false\n")
        state = self.tree / "vendor/extra/branding/diagnostics.state"
        self.assertIn(
            "packages/apps/SetupWizard\tapp/script.xml",
            state.read_text(encoding="utf-8"),
        )
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        code, _, err = self.check("--diagnostics", str(root))
        self.assertEqual(code, 0, err)
        code, _, err = self.check()
        self.assertEqual(code, 1, err)
        self.assertIn("still recorded", err)
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        self.assertEqual(wizard.read_text(encoding="utf-8"), "step\n")
        self.assertEqual(vendor.read_text(encoding="utf-8"), "true\n")
        self.assertFalse(state.exists())
        code, _, err = self.check()
        self.assertEqual(code, 0, err)

    def test_a_stale_diagnostics_patch_is_refused(self):
        root = self.build_diag(wizard_body="moved\n")
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 2)
        self.assertIn("no longer applies", err)

    def test_a_diagnostics_file_at_the_top_is_refused(self):
        root = self.build_diag()
        (root / "stray.patch").write_text("x\n", encoding="utf-8")
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 2)
        self.assertIn("one subdirectory per tree-relative repository path", err)

    def test_a_missing_diagnostics_directory_is_refused(self):
        root = self.tmp / "absent"
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 2)
        self.assertIn("no diagnostics patch directory", err)

    def test_a_diagnostics_directory_without_patches_is_refused(self):
        root = self.tmp / "empty"
        root.mkdir()
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 2)
        self.assertIn("no .patch file in the diagnostics directory", err)

    def test_a_nameless_state_line_is_skipped_on_restore(self):
        root = self.build_diag()
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        state = self.tree / "vendor/extra/branding/diagnostics.state"
        state.write_text(
            "nameless\n" + state.read_text(encoding="utf-8"), encoding="utf-8"
        )
        wizard = self.tree / "packages/apps/SetupWizard/app/script.xml"
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        self.assertEqual(wizard.read_text(encoding="utf-8"), "step\n")
        self.assertFalse(state.exists())

    def test_a_state_entry_without_its_repository_is_skipped_on_restore(self):
        root = self.build_diag()
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        state = self.tree / "vendor/extra/branding/diagnostics.state"
        state.write_text(
            "vendor/nothing\tgone.txt\n" + state.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        code, _, err = self.brand()
        self.assertEqual(code, 0, err)
        self.assertFalse(state.exists())

    def test_two_diagnostics_patches_on_one_file_are_recorded_once(self):
        root = self.build_diag()
        (root / "packages/apps/SetupWizard/second-step.patch").write_text(
            "--- a/app/script.xml\n+++ b/app/script.xml\n@@ -1 +1 @@\n-gone\n+gone2\n",
            encoding="utf-8",
        )
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        wizard = self.tree / "packages/apps/SetupWizard/app/script.xml"
        self.assertEqual(wizard.read_text(encoding="utf-8"), "gone2\n")
        state = self.tree / "vendor/extra/branding/diagnostics.state"
        self.assertEqual(
            state.read_text(encoding="utf-8").count(
                "packages/apps/SetupWizard\tapp/script.xml"
            ),
            1,
        )

    def test_a_diagnostics_repository_outside_the_tree_stops_the_apply(self):
        root = self.build_diag()
        other = root / "vendor/missing"
        other.mkdir()
        (other / "empty.patch").write_text("--- a/none\n+++ b/none\n", encoding="utf-8")
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 2)
        self.assertIn("is missing from the tree", err)

    def test_verify_reports_a_diagnostics_repository_outside_the_tree(self):
        root = self.build_diag()
        other = root / "vendor/missing"
        other.mkdir()
        (other / "empty.patch").write_text("--- a/none\n+++ b/none\n", encoding="utf-8")
        code, _out, err = self.check("--diagnostics", str(root))
        self.assertEqual(code, 1)
        self.assertIn("is missing from the tree", err)

    def test_verify_reports_a_file_without_its_diagnostics_patch(self):
        root = self.build_diag()
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        git(
            "checkout",
            "--",
            "app/script.xml",
            cwd=self.tree / "packages/apps/SetupWizard",
        )
        code, _, err = self.check("--diagnostics", str(root))
        self.assertEqual(code, 1)
        self.assertIn("carries no diagnostics patch", err)

    def test_verify_reports_a_change_no_diagnostics_patch_makes(self):
        root = self.build_diag()
        wizard = self.tree / "packages/apps/SetupWizard"
        (wizard / "app/extra.txt").write_text("base\n", encoding="utf-8")
        git("add", "-A", cwd=wizard)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "extra",
            cwd=wizard,
        )
        code, _, err = self.diagnose(str(root))
        self.assertEqual(code, 0, err)
        (wizard / "app/extra.txt").write_text("noise\n", encoding="utf-8")
        code, _, err = self.check("--diagnostics", str(root))
        self.assertEqual(code, 1)
        self.assertIn("carries a change the diagnostics patches", err)


class OverlaySepologyTest(unittest.TestCase):
    """The module sepolicy: the flat files in one system_ext line, the
    vendor/ subdirectory in one BOARD_VENDOR_SEPOLICY_DIRS line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = Path(self.tmp.name) / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        self.addCleanup(self.tmp.cleanup)

    def selection(self, root, module="mine"):
        directory = root / "modules" / module
        return integrate.Selection(module, [], [], None, directory, None, {})

    def stack(self, files):
        root = Path(self.tmp.name) / "stack"
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        return root

    def test_the_flat_sepolicy_takes_one_system_ext_line(self):
        root = self.stack(
            {
                "modules/mine/overlay/sepolicy/mine.te": "type mine_t;\n",
            }
        )
        lines = integrate.overlay_files(self.tree, self.selection(root))
        self.assertTrue((self.tree / "vendor/extra/mine/sepolicy/mine.te").is_file())
        self.assertEqual(
            lines, ["SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += vendor/extra/mine/sepolicy"]
        )

    def test_the_vendor_subdirectory_takes_one_vendor_line(self):
        root = self.stack(
            {
                "modules/mine/overlay/sepolicy/vendor/mine.te": "type mine_t;\n",
                "modules/mine/overlay/sepolicy/vendor/public/types.te": "type mine_pub;\n",
            }
        )
        lines = integrate.overlay_files(self.tree, self.selection(root))
        self.assertTrue(
            (self.tree / "vendor/extra/mine/sepolicy/vendor/mine.te").is_file()
        )
        self.assertTrue(
            (self.tree / "vendor/extra/mine/sepolicy/vendor/public/types.te").is_file()
        )
        self.assertEqual(
            lines, ["BOARD_VENDOR_SEPOLICY_DIRS += vendor/extra/mine/sepolicy/vendor"]
        )

    def test_a_flat_file_beside_the_vendor_subdirectory_installs_both(self):
        root = self.stack(
            {
                "modules/mine/overlay/sepolicy/mine.te": "type mine_t;\n",
                "modules/mine/overlay/sepolicy/vendor/mine.te": "type mine_t;\n",
            }
        )
        lines = integrate.overlay_files(self.tree, self.selection(root))
        self.assertEqual(
            lines,
            [
                "SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += vendor/extra/mine/sepolicy",
                "BOARD_VENDOR_SEPOLICY_DIRS += vendor/extra/mine/sepolicy/vendor",
            ],
        )

    def verify_lines(self, files, board_lines):
        """Problems verify finds for a module installed by apply's own function."""
        root = self.stack(files)
        integrate.overlay_files(self.tree, self.selection(root))
        problems: list[str] = []
        integrate.verify_overlay_sepolicy(
            self.tree, self.selection(root), "\n".join(board_lines), problems
        )
        return problems

    def test_verify_accepts_a_vendor_only_module(self):
        # ROM run 52187154950: pc-hid has only vendor policy, verify asked the private line.
        files = {"modules/mine/overlay/sepolicy/vendor/mine.te": "type mine_t;\n"}
        line = "BOARD_VENDOR_SEPOLICY_DIRS += vendor/extra/mine/sepolicy/vendor"
        self.assertEqual(self.verify_lines(files, [line]), [])

    def test_verify_asks_the_vendor_line_and_the_vendor_files(self):
        files = {"modules/mine/overlay/sepolicy/vendor/mine.te": "type mine_t;\n"}
        self.assertTrue(self.verify_lines(files, []))
        line = "BOARD_VENDOR_SEPOLICY_DIRS += vendor/extra/mine/sepolicy/vendor"
        root = self.stack(files)
        (self.tree / "vendor/extra/mine/sepolicy/vendor/mine.te").write_text("noise\n")
        problems: list[str] = []
        integrate.verify_overlay_sepolicy(
            self.tree, self.selection(root), line, problems
        )
        self.assertTrue(problems)

    def test_an_empty_sepolicy_directory_writes_nothing(self):
        root = self.stack({})
        (root / "modules/mine/overlay/sepolicy").mkdir(parents=True)
        lines = integrate.overlay_files(self.tree, self.selection(root))
        self.assertEqual(lines, [])

    def test_another_subdirectory_is_refused(self):
        root = self.stack(
            {
                "modules/mine/overlay/sepolicy/other/mine.te": "type mine_t;\n",
            }
        )
        with self.assertRaises(integrate.IntegrationError) as caught:
            integrate.overlay_files(self.tree, self.selection(root))
        self.assertIn("sepolicy subdirectory", str(caught.exception))


class TargetAbiTest(unittest.TestCase):
    """The ABI the apps module resolves, the rules the build applies to the
    same board files: an explicit option wins, a single TARGET_CPU_ABI is
    used, an ambiguous one refuses, and the ABI the build derives from
    TARGET_ARCH when no board file sets one."""

    def boards(self, name, text):
        tree = self.tmp / name
        (tree / "device/vendor/board").mkdir(parents=True)
        (tree / "device/vendor/board/BoardConfig.mk").write_text(text, encoding="utf-8")
        return tree

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_the_board_value_of_target_cpu_abi(self):
        tree = self.boards("single", "TARGET_CPU_ABI := arm64-v8a\n")
        self.assertEqual(integrate.target_abi(tree, "auto"), "arm64-v8a")

    def test_an_ambiguous_board_value_refuses(self):
        tree = self.boards(
            "two", "TARGET_CPU_ABI := arm64-v8a\nTARGET_CPU_ABI := armeabi-v7a\n"
        )
        self.assertEqual(integrate.target_abi(tree, "auto"), "")

    def test_the_arch_the_build_derives_the_abi_from(self):
        tree = self.boards("arch", "TARGET_ARCH := arm64\n")
        self.assertEqual(integrate.target_abi(tree, "auto"), "arm64-v8a")

    def test_an_arch_the_toolchain_has_no_abi_for_stays_refused(self):
        tree = self.boards("exotic", "TARGET_ARCH := riscv64\n")
        self.assertEqual(integrate.target_abi(tree, "auto"), "")

    def test_an_explicit_option_wins_without_board_files(self):
        tree = self.tmp / "empty"
        self.assertEqual(integrate.target_abi(tree, "x86"), "x86")

    def test_no_board_words_and_no_explicit_option_stay_refused(self):
        tree = self.boards("nothing", "# nothing sets the abi\n")
        self.assertEqual(integrate.target_abi(tree, "auto"), "")


class TargetAbiBuildAnswerTest(unittest.TestCase):
    """The build's own TARGET_CPU_ABI wins over the board guessing: the value
    the build itself exported is the one answer a full tree supports."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.board = self.tmp / "device/vendor/board"
        self.board.mkdir(parents=True)
        (self.board / "BoardConfig.mk").write_text(
            "TARGET_CPU_ABI := arm64-v8a\n", encoding="utf-8"
        )

    def test_the_build_answer_wins_even_over_ambiguous_boards(self):
        # The tree of a whole LineageOS checkout: many devices, many answers;
        # the board guessing cannot answer, the build can.
        (self.board / "BoardConfig.mk").write_text(
            "TARGET_CPU_ABI := arm64-v8a\nTARGET_CPU_ABI := x86\n",
            encoding="utf-8",
        )
        (self.tmp / "device/vendor/other").mkdir(parents=True)
        (self.tmp / "device/vendor/other/BoardConfig.mk").write_text(
            "TARGET_CPU_ABI := armeabi-v7a\n", encoding="utf-8"
        )
        with mock.patch.dict(os.environ, {"TARGET_CPU_ABI": "arm64-v8a"}):
            self.assertEqual(integrate.target_abi(self.tmp, "auto"), "arm64-v8a")

    def test_the_board_guessing_says_no_without_the_build_answer(self):
        (self.board / "BoardConfig.mk").write_text(
            "TARGET_CPU_ABI := arm64-v8a\nTARGET_CPU_ABI := x86\n",
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if k != "TARGET_CPU_ABI"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(integrate.target_abi(self.tmp, "auto"), "")

    def test_an_empty_build_answer_falls_back_to_the_boards(self):
        with mock.patch.dict(os.environ, {"TARGET_CPU_ABI": ""}):
            self.assertEqual(integrate.target_abi(self.tmp, "auto"), "arm64-v8a")

    def test_an_explicit_option_beats_the_build_answer(self):
        with mock.patch.dict(os.environ, {"TARGET_CPU_ABI": "arm64-v8a"}):
            self.assertEqual(integrate.target_abi(self.tmp, "x86"), "x86")
