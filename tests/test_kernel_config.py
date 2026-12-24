# SPDX-License-Identifier: Apache-2.0
"""The container kernel fragment check must accept the committed fragment and refuse every drift."""

import contextlib
import importlib.util
import io
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "kernel_config", ROOT / "tools/kernel_config.py"
)
assert SPEC is not None and SPEC.loader is not None
kernel_config = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kernel_config)


class FragmentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.fragment = self.tmp / "container.config"
        self.fragment.write_text(
            "# a comment\n"
            "# an option name in prose is not a setting: CONFIG_FOO=m\n"
            + "".join(f"{option}=y\n" for option in kernel_config.REQUIRED),
            encoding="utf-8",
        )

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = kernel_config.main([*args, "--fragment", str(self.fragment)])
        return code, out.getvalue(), err.getvalue()

    def test_the_committed_fragment_passes(self):
        code, out, err = self.run_tool("check")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("all built in", out)

    def test_a_missing_option_fails(self):
        text = self.fragment.read_text(encoding="utf-8").replace(
            "CONFIG_POSIX_MQUEUE=y\n", ""
        )
        self.fragment.write_text(text, encoding="utf-8")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("CONFIG_POSIX_MQUEUE is missing", err)

    def test_system_v_ipc_is_refused(self):
        self.fragment.write_text(
            self.fragment.read_text(encoding="utf-8") + "CONFIG_SYSVIPC=y\n",
            encoding="utf-8",
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("CONFIG_SYSVIPC=y", err)
        self.assertIn("the kernel requirement", err)

    def test_a_module_fails(self):
        self.fragment.write_text(
            self.fragment.read_text(encoding="utf-8") + "CONFIG_SECCOMP_FILTER=m\n",
            encoding="utf-8",
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("only builds options in", err)

    def test_a_duplicate_option_fails(self):
        self.fragment.write_text(
            self.fragment.read_text(encoding="utf-8") + "CONFIG_USER_NS=y\n",
            encoding="utf-8",
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("CONFIG_USER_NS is set twice", err)

    def test_a_line_that_is_not_a_setting_fails(self):
        self.fragment.write_text(
            self.fragment.read_text(encoding="utf-8") + "USER_NS=y\n", encoding="utf-8"
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("not a CONFIG_...=value line", err)

    def test_an_absent_fragment_is_unusable(self):
        self.fragment.unlink()
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 2)
        self.assertIn("No such file", err)

    def make_tree(self, *parts):
        directory = self.tmp / "tree" / "kernel" / "arch" / "arm64" / "configs"
        directory.mkdir(parents=True, exist_ok=True)
        return self.tmp / "tree"

    def test_install_writes_the_fragment_where_the_name_resolves(self):
        tree = self.make_tree()
        code, out, err = self.run_tool("install", str(tree), "kernel", "arm64")
        self.assertEqual((code, err), (0, ""))
        target = tree / "kernel/arch/arm64/configs/container.config"
        self.assertIn(str(target), out)
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            self.fragment.read_text(encoding="utf-8"),
        )

    def test_install_refuses_an_absolute_source(self):
        tree = self.make_tree()
        code, _, err = self.run_tool("install", str(tree), str(self.tmp), "arm64")
        self.assertEqual(code, 2)
        self.assertIn("relative path inside the tree", err)

    def test_install_refuses_a_source_without_configs(self):
        tree = self.tmp / "tree"
        (tree / "kernel").mkdir(parents=True)
        code, _, err = self.run_tool("install", str(tree), "kernel", "arm64")
        self.assertEqual(code, 2)
        self.assertIn("no kernel configs directory", err)

    def test_install_refuses_an_architecture_that_escapes(self):
        tree = self.make_tree()
        for arch in ("../x", "arm64/x", ""):
            code, _, err = self.run_tool("install", str(tree), "kernel", arch)
            self.assertEqual(code, 2, arch)
            self.assertIn("not an architecture name", err, arch)

    def test_the_cli_entry_point_runs_main(self):
        with (
            mock.patch.object(sys, "argv", ["kernel_config.py", "check"]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(ROOT / "tools/kernel_config.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)
