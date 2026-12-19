# SPDX-License-Identifier: Apache-2.0
"""The integration of the Linux sources into a tree: what apply writes, what verify
refuses, what check-output reads in a build, and how flash drives adb."""

import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_a_tree_without_repo_state_is_refused(self):
        (self.tree / ".repo").rmdir()
        code, _, err = self.apply()
        self.assertEqual(code, 2)
        self.assertIn("not a synced tree", err)

    def test_an_unknown_source_is_refused(self):
        code, _, err = self.call("apply", str(self.tree), "--source", "Nope")
        self.assertEqual(code, 2)
        self.assertIn("no source named Nope", err)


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


if __name__ == "__main__":
    unittest.main()
