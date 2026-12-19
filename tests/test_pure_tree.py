# SPDX-License-Identifier: Apache-2.0
"""pure_tree.py restores a tree shared with Astraloid to pure LineageOS: dirty
projects reset to HEAD, untracked files removed, vendor/extra and the Astraloid
manifest dropped, every other project left alone."""

import contextlib
import importlib.util
import io
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("pure_tree", ROOT / "tools/pure_tree.py")
assert SPEC is not None and SPEC.loader is not None
pure_tree = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pure_tree)


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def make_project(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    git(path, "config", "user.email", "test@localhost")
    git(path, "config", "user.name", "test")
    (path / "tracked.txt").write_text("upstream\n", encoding="utf-8")
    git(path, "add", "tracked.txt")
    git(path, "commit", "-q", "-m", "upstream")
    return path


class PureTreeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.tree = self.tmp / "tree"
        (self.tree / ".repo/local_manifests").mkdir(parents=True)
        make_project(self.tree / "frameworks/base")
        make_project(self.tree / "packages/apps/Launcher3")
        make_project(self.tree / "clean/project")
        dirty = self.tree / "frameworks/base"
        (dirty / "tracked.txt").write_text("patched\n", encoding="utf-8")
        (dirty / "created_by_patch.txt").write_text("new\n", encoding="utf-8")
        (self.tree / ".repo/project.list").write_text(
            "clean/project\nframeworks/base\npackages/apps/Launcher3\n",
            encoding="utf-8",
        )
        extra = self.tree / "vendor/extra"
        (extra / "apps").mkdir(parents=True)
        (extra / "apps/product.mk").write_text(
            "PRODUCT_PACKAGES += x\n", encoding="utf-8"
        )
        (self.tree / "vendor/extra/product.mk").write_text("x\n", encoding="utf-8")
        local = self.tree / ".repo/local_manifests/astraloid.xml"
        local.write_text("<manifest/>\n", encoding="utf-8")
        (self.tree / ".repo/astraloid-synced.xml").write_text(
            "<manifest/>\n", encoding="utf-8"
        )

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pure_tree.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def status(self, project):
        done = subprocess.run(
            ["git", "-C", str(self.tree / project), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout

    def test_restores_patched_projects_and_drops_the_overlay(self):
        code, out, err = self.run_tool(str(self.tree))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.status("frameworks/base"), "")
        self.assertEqual(
            (self.tree / "frameworks/base/tracked.txt").read_text(encoding="utf-8"),
            "upstream\n",
        )
        self.assertFalse((self.tree / "frameworks/base/created_by_patch.txt").exists())
        self.assertEqual(self.status("clean/project"), "")
        self.assertFalse((self.tree / "vendor/extra").exists())
        self.assertFalse((self.tree / ".repo/local_manifests/astraloid.xml").exists())
        self.assertFalse((self.tree / ".repo/astraloid-synced.xml").exists())
        self.assertIn("restored frameworks/base", out)
        self.assertIn("removed vendor/extra", out)

    def test_second_run_finds_a_pure_tree(self):
        self.assertEqual(self.run_tool(str(self.tree))[0], 0)
        code, out, _ = self.run_tool(str(self.tree))
        self.assertEqual(code, 0)
        self.assertIn("tree already pure", out)

    def test_not_a_repo_tree_is_refused(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        code, _, err = self.run_tool(str(plain))
        self.assertEqual(code, 1)
        self.assertIn("not a synced tree", err)

    def fake_repo(self, name, body):
        bindir = self.tmp / name
        bindir.mkdir()
        fake = bindir / "repo"
        fake.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        fake.chmod(0o755)
        return str(bindir) + os.pathsep + os.environ["PATH"]

    def test_tree_without_project_list_uses_repo_list(self):
        (self.tree / ".repo/project.list").unlink()
        path = self.fake_repo(
            "bin-ok",
            "printf 'frameworks/base\\npackages/apps/Launcher3\\n'\n",
        )
        with mock.patch.dict(os.environ, {"PATH": path}, clear=True):
            paths = pure_tree.project_paths(self.tree)
        self.assertEqual(paths, ["frameworks/base", "packages/apps/Launcher3"])

    def test_repo_list_failure_is_reported(self):
        (self.tree / ".repo/project.list").unlink()
        path = self.fake_repo("bin-fail", "echo 'repo failed' >&2\nexit 1\n")
        with (
            mock.patch.dict(os.environ, {"PATH": path}, clear=True),
            self.assertRaises(pure_tree.PureTreeError) as raised,
        ):
            pure_tree.project_paths(self.tree)
        self.assertIn("repo failed", str(raised.exception))

    def test_project_paths_without_repo_is_empty(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(pure_tree.project_paths(empty), [])

    def test_project_without_a_checkout_is_left_alone(self):
        (self.tree / ".repo/project.list").write_text(
            "frameworks/base\nmissing/project\n", encoding="utf-8"
        )
        restored, _ = pure_tree.run(self.tree, out=lambda _line: None)
        self.assertEqual(restored, [self.tree / "frameworks/base"])

    def test_project_with_a_broken_git_dir_fails_loudly(self):
        broken = self.tree / "broken"
        (broken / ".git").mkdir(parents=True)
        (self.tree / ".repo/project.list").write_text("broken\n", encoding="utf-8")
        with self.assertRaises(pure_tree.PureTreeError) as raised:
            pure_tree.run(self.tree, out=lambda _line: None)
        self.assertIn("git status", str(raised.exception))

    def test_project_paths_outside_the_tree_are_refused(self):
        for escape in ("/abs/path", "../escape"):
            with self.assertRaises(pure_tree.PureTreeError) as raised:
                pure_tree.project_dir(self.tree, escape)
            self.assertIn("escapes the tree", str(raised.exception))

    def test_unknown_git_command_is_reported(self):
        with self.assertRaises(pure_tree.PureTreeError) as raised:
            pure_tree.git(self.tree / "frameworks/base", "no-such-git-command")
        self.assertIn("git no-such-git-command", str(raised.exception))

    def test_a_git_project_is_never_removed_as_the_overlay(self):
        project = make_project(self.tree / "vendor/extra")
        with self.assertRaises(pure_tree.PureTreeError) as raised:
            pure_tree.remove(self.tree, Path("vendor/extra"), [])
        self.assertIn("a git project", str(raised.exception))
        self.assertTrue((project / ".git").exists())

    def test_remove_handles_files_and_absent_paths(self):
        removed = []
        pure_tree.remove(self.tree, Path(".repo/missing.xml"), removed)
        self.assertEqual(removed, [])
        (self.tree / ".repo/one.xml").write_text("x\n", encoding="utf-8")
        pure_tree.remove(self.tree, Path(".repo/one.xml"), removed)
        self.assertEqual(removed, [Path(".repo/one.xml")])

    def test_usage_error(self):
        code, _, err = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("usage", err)

    def test_entry_point(self):
        argv = ["pure_tree.py", str(self.tree)]
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as exited,
        ):
            runpy.run_path(str(ROOT / "tools/pure_tree.py"), run_name="__main__")
        self.assertEqual(exited.exception.code, 0)
        self.assertFalse((self.tree / "vendor/extra").exists())
