# SPDX-License-Identifier: Apache-2.0
"""The defaults module: the sourceless module shape of the contract registry,
the tree files and options.conf that apply writes and verify reads, the
values the caller sets, and the runs of use_linux_android for it."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("modules", TOOLS / "module_registry.py")
assert SPEC is not None and SPEC.loader is not None
modules = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(modules)
INT = importlib.util.spec_from_file_location("integrate", TOOLS / "integrate.py")
assert INT is not None and INT.loader is not None
integrate = importlib.util.module_from_spec(INT)
INT.loader.exec_module(integrate)
PS = importlib.util.spec_from_file_location("patchset", TOOLS / "patchset.py")
assert PS is not None and PS.loader is not None
patchset = importlib.util.module_from_spec(PS)
PS.loader.exec_module(patchset)
UL = importlib.util.spec_from_file_location(
    "use_linux_android", TOOLS / "use_linux_android.py"
)
assert UL is not None and UL.loader is not None
use_linux_android = importlib.util.module_from_spec(UL)
UL.loader.exec_module(use_linux_android)


def run_tool(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


class PlainRepo(unittest.TestCase):
    """A repository with one sourceless module, plain, and a synced fake tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
        (extra / "BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )
        base = self.repo / "modules/plain"
        (base / "overlay/data").mkdir(parents=True)
        (base / "README.md").write_text("# plain\n", encoding="utf-8")
        (base / "overlay/product.mk").write_text(
            "PRODUCT_PACKAGES += plain\n", encoding="utf-8"
        )
        (base / "overlay/settings.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        (base / "overlay/data/value.conf").write_text("value=1\n", encoding="utf-8")
        bare = self.repo / "modules/bare"
        bare.mkdir(parents=True)
        (bare / "README.md").write_text("# bare\n", encoding="utf-8")
        self.contract = {
            "version": 1,
            # a contract always declares sources; these modules use none
            "sources": {
                "unused": {
                    "url": "https://example.invalid/owner/unused",
                    "commit": "a" * 40,
                    "path": "external/unused",
                }
            },
            "modules": [
                {
                    "name": "plain",
                    "description": "plain module",
                    "sources": [],
                    "options": {
                        "alpha": {"description": "alpha option", "default": "1"},
                        "beta": {"description": "beta option", "default": "2"},
                    },
                    "files": [
                        "modules/plain/README.md",
                        "modules/plain/overlay/product.mk",
                        "modules/plain/overlay/settings.sh",
                        "modules/plain/overlay/data/value.conf",
                    ],
                },
                {
                    "name": "bare",
                    "description": "bare module",
                    "sources": [],
                    "files": ["modules/bare/README.md"],
                },
            ],
        }
        self.contract_path = self.repo / "contract/interfaces.json"
        self.contract_path.parent.mkdir()
        self.contract_path.write_text(json.dumps(self.contract), encoding="utf-8")

    def call_integrate(self, *args):
        return run_tool(integrate, [*args, "--contract", str(self.contract_path)])

    def conf(self):
        return (self.tree / "vendor/extra/plain/options.conf").read_text(
            encoding="utf-8"
        )


class RegistryTest(PlainRepo):
    def test_the_sourceless_modules_are_declared_and_checked(self):
        code, out, err = run_tool(
            modules, ["--contract", str(self.contract_path), "check"]
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 module(s): bare, plain", out)
        declared = modules.load(self.contract_path)
        self.assertEqual(declared["plain"]["sources"], [])
        self.assertEqual(
            declared["plain"]["overlay"],
            [
                (self.repo / f"modules/plain/overlay/{relative}", relative)
                for relative in ("product.mk", "settings.sh", "data/value.conf")
            ],
        )
        self.assertEqual(declared["bare"]["overlay"], [])

    def test_a_sourceless_declaration_and_options_are_validated(self):
        base = json.loads(json.dumps(self.contract))
        cases = [
            (
                lambda c: c["modules"][0].__setitem__(
                    "patches", "modules/plain/patches"
                ),
                "without sources declares no patches",
            ),
            (
                lambda c: (
                    c["modules"][0].update(sources="x", patches="modules/plain/patches")
                    or c["modules"][0].pop("options")
                ),
                "sources must be a list of source names",
            ),
            (
                lambda c: c["modules"][0].__setitem__("options", {}),
                "options must be a non-empty object",
            ),
            (
                lambda c: c["modules"][0].__setitem__("options", "x"),
                "options must be a non-empty object",
            ),
            (
                lambda c: c["modules"][0].__setitem__("options", {"ALPHA": {}}),
                "is not [a-z][a-z0-9_]*",
            ),
            (
                lambda c: c["modules"][0].__setitem__("options", {"alpha": {}}),
                "option alpha must declare exactly description, default",
            ),
            (
                lambda c: c["modules"][0]["options"]["alpha"].__setitem__(
                    "description", ""
                ),
                "description must be a non-empty string",
            ),
            (
                lambda c: c["modules"][0]["options"]["alpha"].__setitem__(
                    "default", None
                ),
                "default must be a single-line string",
            ),
            (
                lambda c: c["modules"][0]["options"]["alpha"].__setitem__(
                    "default", "a\nb"
                ),
                "single-line",
            ),
            (
                lambda c: c["modules"][0].__setitem__("extra", "x"),
                "must declare exactly",
            ),
        ]
        for mutate, expected in cases:
            contract = json.loads(json.dumps(base))
            mutate(contract)
            with self.subTest(expected=expected):
                with self.assertRaises(modules.ModuleError) as caught:
                    modules.validate(contract, self.repo, "contract")
                self.assertIn(expected, str(caught.exception))

    def test_options_on_a_module_with_sources_are_carried(self):
        contract = json.loads(json.dumps(self.contract))
        contract["sources"] = {
            "up": {
                "url": "https://example.invalid/owner/up",
                "commit": "a" * 40,
                "path": "apps/up",
            }
        }
        patches = self.repo / "modules/sour/patches/up"
        patches.mkdir(parents=True)
        (patches / "0001-up.patch").write_text(
            "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n", encoding="utf-8"
        )
        contract["modules"] = [
            {
                "name": "sour",
                "description": "sourced module",
                "sources": ["up"],
                "patches": "modules/sour/patches",
                "files": ["modules/sour/patches/up/0001-up.patch"],
                "options": {"alpha": {"description": "x", "default": "1"}},
            }
        ]
        declared = modules.validate(contract, self.repo, "contract")
        self.assertEqual(
            declared["sour"]["options"],
            {"alpha": {"description": "x", "default": "1"}},
        )
        contract["modules"][0]["options"]["alpha"]["default"] = "1\n2"
        with self.assertRaises(modules.ModuleError) as caught:
            modules.validate(contract, self.repo, "contract")
        self.assertIn("single-line", str(caught.exception))

    def test_patchset_loads_a_contract_with_a_module_without_patches(self):
        sets, problems = patchset.all_sets(self.contract["sources"], self.contract_path)
        self.assertEqual(problems, [])
        self.assertEqual(sum(len(patches) for patches in sets.values()), 0)


class InstallPlainTest(PlainRepo):
    def test_apply_installs_the_files_the_conf_and_verifies(self):
        code, out, err = self.call_integrate(
            "apply", str(self.tree), "--module", "plain"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("no source", out)
        dest = self.tree / "vendor/extra/plain"
        for relative in ("product.mk", "settings.sh", "data/value.conf"):
            self.assertEqual(
                (dest / relative).read_text(encoding="utf-8"),
                (self.repo / f"modules/plain/overlay/{relative}").read_text(
                    encoding="utf-8"
                ),
            )
        self.assertIn("alpha=1", self.conf())
        self.assertIn("beta=2", self.conf())
        inherit = (self.tree / "vendor/extra/product.mk").read_text(encoding="utf-8")
        self.assertIn("vendor/extra/plain/product.mk", inherit)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("# >>> plain", board)
        self.assertFalse((self.tree / ".repo/local_manifests").exists())
        code, out, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_rerun_is_idempotent(self):
        self.assertEqual(
            self.call_integrate("apply", str(self.tree), "--module", "plain")[0],
            0,
        )
        before = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "plain")
        self.assertEqual((code, err), (0, ""), err)
        after = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        self.assertEqual(before, after)

    def test_the_caller_values_win_and_survive_a_rerun(self):
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "plain", "--option", "beta=9"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("beta=9", self.conf())
        self.assertIn("alpha=1", self.conf())
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "plain")
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("beta=9", self.conf())
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "plain", "--option", "beta=7"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("beta=7", self.conf())

    def test_option_refusals(self):
        for args, expected in (
            (["--module", "bare", "--option", "alpha=1"], "declares no options"),
            (["--module", "plain", "--option", "gamma=3"], "no option named gamma"),
            (["--module", "plain", "--option", "beta"], "use KEY=VALUE"),
            (["--module", "plain", "--option", "beta="], "use KEY=VALUE"),
            (["--module", "plain", "--option", "BETA=2"], "use KEY=VALUE"),
            (
                ["--module", "plain", "--option", "beta=1", "--option", "beta=2"],
                "beta is given twice",
            ),
        ):
            with self.subTest(args=args):
                code, _, err = self.call_integrate("apply", str(self.tree), *args)
                self.assertEqual(code, 2)
                self.assertIn(expected, err)

    def test_a_conf_the_module_does_not_declare_is_refused_and_flagged(self):
        self.call_integrate("apply", str(self.tree), "--module", "plain")
        conf = self.tree / "vendor/extra/plain/options.conf"
        with conf.open("a", encoding="utf-8") as handle:
            handle.write("gamma=3\n")
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "plain")
        self.assertEqual(code, 2)
        self.assertIn("no option named gamma", err)
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        self.assertEqual(code, 1)
        self.assertIn("no option named gamma", err)
        conf.write_text("# a comment\n\nalpha=\nbeta=2\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        # an empty value is legal: the caller set no value, the module
        # applies nothing for the option and records no step
        self.assertEqual((code, err), (0, ""), err)
        conf.write_text("# a comment\n\nalpha\nbeta=2\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        self.assertEqual(code, 1)
        self.assertIn("the option carries no value", err)
        conf.write_text("# a comment\n\nalpha=1\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        self.assertEqual(code, 1)
        self.assertIn("no beta: re-run apply", err)

    def test_an_empty_option_default_is_legal_and_the_caller_sets_the_value(self):
        """An unset option (default "") applies nothing until the caller sets it."""
        base = json.loads(json.dumps(self.contract))
        base["modules"][0]["options"]["alpha"]["default"] = ""
        self.contract_path.write_text(json.dumps(base), encoding="utf-8")
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "plain")
        self.assertEqual((code, err), (0, ""), err)
        conf = (self.tree / "vendor/extra/plain/options.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("alpha=\n", conf)
        self.assertNotIn("alpha=1", conf)
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "plain", "--option", "alpha=4"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("alpha=4\n", self.conf())
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "plain")
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("alpha=4\n", self.conf())

    def test_verify_reports_drifted_copies_and_board(self):
        self.call_integrate("apply", str(self.tree), "--module", "plain")
        (self.tree / "vendor/extra/plain/settings.sh").write_text(
            "x\n", encoding="utf-8"
        )
        (self.tree / "vendor/extra/plain/data/value.conf").unlink()
        (self.tree / "vendor/extra/BoardConfigExtra.mk").write_text(
            "unrecognised\n", encoding="utf-8"
        )
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "plain"
        )
        self.assertEqual(code, 1)
        self.assertIn("not this repository's file", err)
        self.assertIn("data/value.conf: missing", err)
        self.assertIn("block is missing", err)

    def test_check_output_passes_without_sources(self):
        self.call_integrate("apply", str(self.tree), "--module", "plain")
        out = self.tmp / "out"
        out.mkdir()
        code, _, err = run_tool(
            integrate,
            [
                "check-output",
                str(out),
                "--tree",
                str(self.tree),
                "--module",
                "plain",
                "--contract",
                str(self.contract_path),
            ],
        )
        self.assertEqual((code, err), (0, ""), err)


class ToolchainPlainTest(PlainRepo):
    def setUp(self):
        super().setUp()
        self.stack = self.tmp / "stack"
        shutil.copytree(TOOLS, self.stack / "tools")
        (self.stack / "contract").mkdir()
        shutil.copy(self.contract_path, self.stack / "contract/interfaces.json")
        shutil.copytree(self.repo / "modules", self.stack / "modules")

    def test_run_installs_the_module_and_the_options(self):
        out = io.StringIO()
        use_linux_android.run(
            self.tree,
            self.stack,
            module="plain",
            sync=False,
            options={"beta": "5"},
            out=out.write,
        )
        self.assertIn("plain: no source", out.getvalue())
        self.assertIn("beta=5", self.conf())
        self.assertTrue((self.tree / ".repo/local_manifests/plain.xml").is_file())

    def test_a_sourceless_module_refuses_sources(self):
        with self.assertRaises(use_linux_android.StackError) as caught:
            use_linux_android.run(
                self.tree,
                self.stack,
                "up down",
                module="plain",
                sync=False,
                out=lambda _line: None,
            )
        self.assertIn("has no sources: drop --sources", str(caught.exception))

    def test_the_cli_reads_the_options_and_the_environment(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {"LINUX_ANDROID_OPTIONS": "alpha=6"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = use_linux_android.main(
                [
                    "--tree",
                    str(self.tree),
                    "--stack",
                    str(self.stack),
                    "--module",
                    "plain",
                    "--no-sync",
                ]
            )
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertIn("alpha=6", self.conf())

    def test_bad_pairs_are_refused(self):
        for pairs in (["beta"], ["beta="], ["a=1", "a=2"]):
            with self.assertRaises(use_linux_android.StackError):
                use_linux_android.option_values(pairs)


class RuntimeScriptsTest(unittest.TestCase):
    def test_the_shell_tests_of_the_module_pass(self):
        script = ROOT / "modules/defaults/tests/test.sh"
        result = subprocess.run(
            ["sh", str(script)], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class RealDefaultsTest(unittest.TestCase):
    """The real defaults module installed into a fake tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.stack = self.tmp / "stack"
        (self.stack / "contract").mkdir(parents=True)
        shutil.copytree(ROOT / "modules", self.stack / "modules")
        shutil.copy(
            ROOT / "contract/interfaces.json",
            self.stack / "contract/interfaces.json",
        )
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
        (extra / "BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )

    def call_integrate(self, *args):
        return run_tool(
            integrate,
            [*args, "--contract", str(self.stack / "contract/interfaces.json")],
        )

    def test_the_real_defaults_module_installs_and_verifies(self):
        code, out, err = self.call_integrate(
            "apply", str(self.tree), "--module", "defaults"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("no source", out)
        dest = self.tree / "vendor/extra/defaults"
        for relative in (
            "Android.bp",
            "product.mk",
            "defaults-settings.sh",
            "defaults-settings.rc",
            "init/defaults-swappiness.sh",
            "init/defaults-swappiness.rc",
        ):
            self.assertEqual(
                (dest / relative).read_text(encoding="utf-8"),
                (ROOT / f"modules/defaults/overlay/{relative}").read_text(
                    encoding="utf-8"
                ),
            )
        declared = modules.load(ROOT / "contract/interfaces.json")["defaults"]
        values = {key: option["default"] for key, option in declared["options"].items()}
        self.assertEqual(
            (dest / "options.conf").read_text(encoding="utf-8"),
            integrate.options_text(declared, values),
        )
        self.assertIn(
            "peak_refresh_rate=\n", (dest / "options.conf").read_text(encoding="utf-8")
        )
        self.assertIn(
            "min_refresh_rate=\n", (dest / "options.conf").read_text(encoding="utf-8")
        )
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "defaults"
        )
        self.assertEqual((code, err), (0, ""), err)

    def test_the_caller_sets_the_unset_refresh_rate_values(self):
        code, _, err = self.call_integrate(
            "apply",
            str(self.tree),
            "--module",
            "defaults",
            "--option",
            "peak_refresh_rate=144",
            "--option",
            "min_refresh_rate=90",
        )
        self.assertEqual((code, err), (0, ""), err)
        conf = (self.tree / "vendor/extra/defaults/options.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("peak_refresh_rate=144\n", conf)
        self.assertIn("min_refresh_rate=90\n", conf)
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "defaults"
        )
        self.assertEqual((code, err), (0, ""), err)
        conf = (self.tree / "vendor/extra/defaults/options.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("peak_refresh_rate=144\n", conf)
        self.assertIn("min_refresh_rate=90\n", conf)

    def test_the_real_contract_declares_the_defaults_module(self):
        declared = modules.load(ROOT / "contract/interfaces.json")
        self.assertEqual(
            sorted(declared),
            [
                "adaptive-refresh",
                "apps",
                "branding",
                "container-profile",
                "defaults",
                "dock",
                "filesystems",
                "linux",
                "pc-hid",
                "pc-image",
                "pixel-shift",
            ],
        )
        self.assertEqual(
            list(declared["defaults"]["options"]),
            [
                "screen_off_timeout",
                "peak_refresh_rate",
                "min_refresh_rate",
                "lockscreen_disabled",
                "ui_night_mode",
                "wifi_scan_throttle_enabled",
                "vm_swappiness",
            ],
        )
        self.assertIsNone(modules.kernel_fragment(declared["defaults"]))
