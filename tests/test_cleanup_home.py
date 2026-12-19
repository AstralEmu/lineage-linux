# SPDX-License-Identifier: Apache-2.0
"""cleanup_home.py removes the old standalone home only when it is safe: never the
active home, never the Astraloid home, never a home with unexpected content."""

import contextlib
import importlib.util
import io
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "cleanup_home", ROOT / "tools/cleanup_home.py"
)
assert SPEC is not None and SPEC.loader is not None
cleanup_home = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cleanup_home)


class CleanupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.old = self.tmp / "lineage-linux"
        self.active = self.tmp / "astraloid"
        (self.old / "tree/.repo").mkdir(parents=True)
        (self.old / "home").mkdir()
        self.active.mkdir()

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cleanup_home.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def fake_du(self, stdout="12G\t/x\n", returncode=0):
        return mock.patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], returncode, stdout, ""),
        )

    def test_removes_only_the_partial_tree(self):
        with self.fake_du():
            code, out, err = self.run_tool(str(self.old), str(self.active))
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertIn("12G", out)
        self.assertIn("removed", out)
        self.assertFalse(self.old.exists())

    def test_absent_home_is_left_alone(self):
        code, out, _ = self.run_tool(str(self.tmp / "gone"), str(self.active))
        self.assertEqual(code, 0)
        self.assertIn("absent", out)

    def test_active_home_is_refused(self):
        code, out, _ = self.run_tool(str(self.active), str(self.active))
        self.assertEqual(code, 0)
        self.assertIn("active home", out)
        self.assertTrue(self.active.exists())

    def test_root_and_overlapping_homes_are_refused(self):
        self.assertIn("overlaps", cleanup_home.keep_reason(Path("/"), self.active))
        self.assertIn(
            "overlaps", cleanup_home.keep_reason(self.tmp, self.tmp / "astraloid")
        )
        self.assertIn(
            "overlaps",
            cleanup_home.keep_reason(self.active / "tree", self.active),
        )

    def test_other_name_is_refused(self):
        other = self.tmp / "other"
        other.mkdir()
        code, out, _ = self.run_tool(str(other), self.active)
        self.assertEqual(code, 0)
        self.assertIn("not the old standalone home", out)
        self.assertTrue(other.exists())

    def test_unexpected_entries_are_refused(self):
        (self.old / "ccache").mkdir()
        (self.old / "build-start").write_text("x", encoding="utf-8")
        code, out, _ = self.run_tool(str(self.old), str(self.active))
        self.assertEqual(code, 0)
        self.assertIn("unexpected entries: build-start, ccache", out)
        self.assertTrue(self.old.exists())

    def test_file_or_symlink_is_refused(self):
        plain = self.tmp / "not-a-dir"
        plain.write_text("x", encoding="utf-8")
        self.assertIn("not a directory", cleanup_home.contents_reason(plain))
        link = self.tmp / "lineage-linux-link"
        link.symlink_to(self.active)
        self.assertIn("not a directory", cleanup_home.contents_reason(link))

    def test_home_must_be_an_empty_directory(self):
        home = self.old / "home"
        home.rmdir()
        home.write_text("x", encoding="utf-8")
        self.assertIn(
            "home/ is not an empty directory", cleanup_home.contents_reason(self.old)
        )
        home.unlink()
        home.mkdir()
        (home / "cache").write_text("x", encoding="utf-8")
        self.assertIn(
            "home/ is not an empty directory", cleanup_home.contents_reason(self.old)
        )
        (home / "cache").unlink()
        self.assertEqual(cleanup_home.contents_reason(self.old), "")
        home.rmdir()
        self.assertEqual(cleanup_home.contents_reason(self.old), "")

    def test_dangling_symlink_is_not_removed(self):
        old = self.tmp / "lineage-linux"
        shutil.rmtree(old)
        old.symlink_to(self.tmp / "nowhere")
        code, out, _ = self.run_tool(str(old), str(self.active))
        self.assertEqual(code, 0)
        self.assertIn("kept", out)
        self.assertTrue(old.is_symlink())

    def test_size_falls_back_when_du_fails(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("no du")):
            self.assertIn("unavailable", cleanup_home.size_of(self.old))
        with self.fake_du(stdout="", returncode=1):
            self.assertIn("du failed", cleanup_home.size_of(self.old))

    def test_usage_error(self):
        code, _, err = self.run_tool(str(self.old))
        self.assertEqual(code, 2)
        self.assertIn("usage", err)

    def test_entry_point(self):
        argv = ["cleanup_home.py", str(self.old), str(self.active)]
        with (
            mock.patch.object(sys, "argv", argv),
            self.fake_du(),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as exited,
        ):
            runpy.run_path(str(ROOT / "tools/cleanup_home.py"), run_name="__main__")
        self.assertEqual(exited.exception.code, 0)
        self.assertFalse(self.old.exists())


class RepoStateTest(unittest.TestCase):
    def test_mode_is_documented(self):
        text = (ROOT / "tools/cleanup_home.py").read_text(encoding="utf-8")
        self.assertIn(
            "Remove the old standalone home of the runner when it is safe to do so.",
            text,
        )
