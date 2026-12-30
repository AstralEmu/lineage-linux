# SPDX-License-Identifier: Apache-2.0
"""The adaptive refresh module: the contract declaration with its mode option,
the conf the apply renders, and the tree files apply writes and verify accepts."""

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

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

CONTRACT = ROOT / "contract" / "interfaces.json"
MODULE = "adaptive-refresh"


def run_tool(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def fake_tree(tmp: Path) -> Path:
    """A synced tree with the vendor/extra hooks the apply and verify read."""
    tree = tmp / "tree"
    (tree / ".repo").mkdir(parents=True)
    device = tree / "device" / "vendor" / "board"
    device.mkdir(parents=True)
    (device / "BoardConfigCommon.mk").write_text(
        "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
    )
    (device / "AndroidProducts.mk").write_text(
        "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
    )
    (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
    extra = tree / "vendor" / "extra"
    extra.mkdir(parents=True)
    (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
    (extra / "BoardConfigExtra.mk").write_text(
        "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
    )
    return tree


class AdaptiveRefreshModule(unittest.TestCase):
    """The module the contract declares and the apply installs."""

    def test_the_contract_declares_the_module(self):
        declared = modules.load(CONTRACT)
        self.assertIn(MODULE, declared)
        entry = declared[MODULE]
        self.assertEqual(entry["sources"], [])
        self.assertEqual(
            entry["options"]["mode"]["default"],
            "auto",
            "the entry mode option defaults to auto",
        )
        names = {p.name for p in entry["files"]}
        for wanted in (
            "README.md",
            "adaptive-refresh.sh",
            "adaptive-refresh.rc",
            "Android.bp",
            "product.mk",
        ):
            self.assertIn(wanted, names)
        self.assertEqual(
            modules.kernel_fragment(entry),
            None,
            "the module carries no kernel fragment",
        )
        code, out, _ = run_tool(modules, ["check"])
        self.assertEqual((code, ""), (0, ""))
        self.assertIn(MODULE, out)

    def test_apply_writes_the_tree_files_and_the_conf(self):
        declared = modules.load(CONTRACT)
        files = declared[MODULE]
        self.assertTrue(all(path.is_file() for path in files["files"]))
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            tree = fake_tree(tmp)
            code, out, err = run_tool(
                integrate,
                ["apply", str(tree), "--module", MODULE, "--contract", str(CONTRACT)],
            )
            self.assertEqual((code, err), (0, ""), err)
            self.assertIn("no source", out)
            dest = tree / "vendor" / "extra" / MODULE
            for relative in (
                "Android.bp",
                "product.mk",
                "adaptive-refresh.sh",
                "adaptive-refresh.rc",
                "entry/Android.bp",
                "entry/AndroidManifest.xml",
                "entry/src/org/lineageos/refresh/entry/ModePolicy.java",
                "entry/src/org/lineageos/refresh/entry/AdaptiveRefreshEntryActivity.java",
                "entry/res/values/strings.xml",
                "entry/res/values/themes.xml",
                "entry/res/values-fr/strings.xml",
            ):
                self.assertEqual(
                    (dest / relative).read_text(encoding="utf-8"),
                    (ROOT / "modules" / MODULE / "overlay" / relative).read_text(
                        encoding="utf-8"
                    ),
                    relative,
                )
            conf = (dest / "options.conf").read_text(encoding="utf-8")
            self.assertIn("mode=auto", conf, "the declared default is rendered")
            board = (tree / "vendor" / "extra" / "BoardConfigExtra.mk").read_text(
                encoding="utf-8"
            )
            self.assertIn("# >>> adaptive-refresh", board)
            inherit = (tree / "vendor" / "extra" / "product.mk").read_text(
                encoding="utf-8"
            )
            self.assertIn("vendor/extra/adaptive-refresh/product.mk", inherit)
            self.assertFalse((tree / ".repo" / "local_manifests").exists())
            code, _, err = run_tool(
                integrate,
                ["verify", str(tree), "--module", MODULE, "--contract", str(CONTRACT)],
            )
            self.assertEqual((code, err), (0, ""), err)

    def test_the_caller_mode_option_is_rendered_and_survives_a_rerun(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            tree = fake_tree(tmp)
            code, _, err = run_tool(
                integrate,
                [
                    "apply",
                    str(tree),
                    "--module",
                    MODULE,
                    "--option",
                    "mode=120",
                    "--contract",
                    str(CONTRACT),
                ],
            )
            self.assertEqual((code, err), (0, ""), err)
            conf = tree / "vendor" / "extra" / MODULE / "options.conf"
            self.assertIn("mode=120", conf.read_text(encoding="utf-8"))
            code, _, err = run_tool(
                integrate,
                ["apply", str(tree), "--module", MODULE, "--contract", str(CONTRACT)],
            )
            self.assertEqual((code, err), (0, ""), err)
            conf = tree / "vendor" / "extra" / MODULE / "options.conf"
            self.assertIn(
                "mode=120",
                conf.read_text(encoding="utf-8"),
                "a rerun without the option keeps the caller value",
            )
