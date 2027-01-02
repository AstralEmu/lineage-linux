#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The platform patch sets: layout, apply, restore and the read out state.

The module under test is loaded from tools/ and its root is pointed at a fake
repository tree, the way the workflows call it.
"""

import contextlib
import importlib.util
import io
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent

MODIFY = [
    "diff --git a/private/a.te b/private/a.te",
    "--- a/private/a.te",
    "+++ b/private/a.te",
    "@@ -1,2 +1,3 @@",
    " first",
    "+second",
    " last2",
]
ADD = [
    "diff --git a/private/b.te b/private/b.te",
    "new file mode 100644",
    "--- /dev/null",
    "+++ b/private/b.te",
    "@@ -0,0 +1 @@",
    "+new",
]


# The hunks a second set needs: they compose over the first set's content in
# either order, so the test can apply the sets one after the other.
THIRD = [
    "diff --git a/private/a.te b/private/a.te",
    "--- a/private/a.te",
    "+++ b/private/a.te",
    "@@ -1,3 +1,4 @@",
    " first",
    " second",
    " last2",
    "+third",
]
EXTRA = [
    "diff --git a/private/b.te b/private/b.te",
    "--- a/private/b.te",
    "+++ b/private/b.te",
    "@@ -1 +1,2 @@",
    " new",
    "+extra",
]
BEYOND = [
    "diff --git a/private/a.te b/private/a.te",
    "--- a/private/a.te",
    "+++ b/private/a.te",
    "@@ -1,3 +1,4 @@",
    " first",
    " second",
    " last2",
    "+beyond",
    "diff --git a/private/c.te b/private/c.te",
    "--- a/private/c.te",
    "+++ b/private/c.te",
    "@@ -1,2 +1,3 @@",
    " old",
    "+touched",
    " hand",
    "diff --git a/private/c2.te b/private/c2.te",
    "--- a/private/c2.te",
    "+++ b/private/c2.te",
    "@@ -1,2 +1,3 @@",
    " old2",
    "+touched",
    " hand",
]


def load():
    """The module under test, with tools/ on the path for its siblings."""
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location(
        "platform_patches", ROOT / "tools/platform_patches.py"
    )
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)  # type: ignore[union-attr]
    return found  # type: ignore[return-value]


def write_patch(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class PlatformPatchesTest(unittest.TestCase):
    """The set layout, the apply/restore cycle and every refusal."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pp = load()
        self.pp.ROOT = self.root
        self.tree = self.root / "tree"
        (self.tree / "system/sepolicy/private").mkdir(parents=True)
        policy = self.tree / "system/sepolicy"
        subprocess.run(["git", "init", "-q"], check=False, cwd=policy)
        (policy / "private/a.te").write_text("first\nlast2\n", encoding="utf-8")
        (policy / "private/c.te").write_text("old\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"], check=True, capture_output=True, cwd=policy
        )
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@l", "commit", "-qm", "x"],
            check=True,
            capture_output=True,
            cwd=policy,
        )
        sets = self.root / "modules/pc/platform-patches"
        sets.mkdir(parents=True)
        write_patch(sets / "0001-modify.patch", MODIFY)
        write_patch(sets / "0002-add.patch", ADD)

    def cli(self, *argv):
        """(stdout, stderr, code) of one run; an argparse refusal is code 2."""
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.pp.main(list(argv))
            except SystemExit as stop:
                code = stop.code
        return out.getvalue(), err.getvalue(), int(code or 0)

    def run_tool_here(self, *argv):
        """stdout and exit status of one CLI run that must succeed."""
        out, _, code = self.cli(*argv)
        return out, code

    def error_stream_text(self, *argv):
        """stderr of one CLI run, whatever its exit."""
        _, err, _ = self.cli(*argv)
        return err

    def stack_run(self, what, *args):
        """stdout of one stack call on the fixture set, and its return."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = getattr(self.pp, what)(
                self.root, str(self.tree), ["pc"], out=out.write
            )
        return out.getvalue(), code

    def test_check_reads_the_layout(self):
        buf = io.StringIO()
        self.pp.check(self.root, ["pc"], out=buf.write)
        self.assertIn("pc: 2 platform patch(es)", buf.getvalue())

    def test_apply_and_status_and_restore(self):
        out, code = self.stack_run("apply_tree")
        self.assertEqual(code, None)
        self.assertIn("pc: 2 platform patch(es) applied", out)
        policy = self.tree / "system/sepolicy"
        self.assertEqual(
            (policy / "private/a.te").read_text(encoding="utf-8"),
            "first\nsecond\nlast2\n",
        )
        self.assertIn("new\n", (policy / "private/b.te").read_text(encoding="utf-8"))
        self.assertEqual(
            self.pp.states(self.root, str(self.tree), ["pc"]), {"pc": "applied"}
        )
        out, code = self.stack_run("restore_tree")
        self.assertEqual(code, None)
        self.assertIn("pc: 2 platform patch(es) restored", out)
        self.assertEqual(
            (policy / "private/a.te").read_text(encoding="utf-8"), "first\nlast2\n"
        )
        self.assertFalse((policy / "private/b.te").exists())
        self.assertEqual(
            self.pp.states(self.root, str(self.tree), ["pc"]), {"pc": "off"}
        )

    def test_an_applied_sibling_set_is_a_legal_preimage(self):
        """The sets stack: another module's applied set is a legal pre-image."""
        share = self.root / "modules/pd/platform-patches"
        share.mkdir(parents=True)
        # The pd set shares private/a.te with the pc set and gets the file
        # that the pc set created: both hunks compose over the pc content.
        write_patch(share / "0001-share-the-file.patch", THIRD)
        write_patch(share / "0002-share-the-added-file.patch", EXTRA)
        out, code = self.stack_run("apply_tree")
        self.assertEqual(code, None)
        self.assertIn("pc: 2 platform patch(es) applied", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(
                self.pp.apply_tree(self.root, str(self.tree), ["pd"], out=buf.write),
                None,
            )
        self.assertIn("pd: 2 platform patch(es) applied", buf.getvalue())
        self.assertEqual(
            (self.tree / "system/sepolicy/private/a.te").read_text(encoding="utf-8"),
            "first\nsecond\nlast2\nthird\n",
        )
        self.assertEqual(
            (self.tree / "system/sepolicy/private/b.te").read_text(encoding="utf-8"),
            "new\nextra\n",
        )
        # pc reads as moved from here on: pd stands on its own files. The
        # restore runs the whole stack: the sets come off in the reverse
        # order and the changes of the sets still standing are not the
        # restored set's leftover.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.pp.restore_tree(self.root, str(self.tree), out=buf.write)
        out = buf.getvalue()
        self.assertEqual(
            (self.tree / "system/sepolicy/private/a.te").read_text(encoding="utf-8"),
            "first\nlast2\n",
        )
        self.assertFalse((self.tree / "system/sepolicy/private/b.te").exists())
        self.assertEqual(
            self.pp.states(self.root, str(self.tree), ["pc"]), {"pc": "off"}
        )

    def test_a_hand_edit_that_no_set_explains_refuses_the_apply(self):
        """A modification by nobody of the stack still refuses the apply."""
        (
            self.tree
            / "system/sepology".replace("sepology", "sepolicy")
            / "private/a.te"
        ).write_text("first\nlast2\nhand\n", encoding="utf-8")
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.stack_run("apply_tree")
        self.assertIn("modified before apply", str(raised.exception))

    def test_a_hand_edit_beyond_the_applied_sets_refuses_the_apply(self):
        """An applied set explains its own files, not the rest of the tree."""
        _out, code = self.stack_run("apply_tree")
        self.assertEqual(code, None)
        beyond = self.root / "modules/pz/platform-patches"
        beyond.mkdir(parents=True)
        write_patch(beyond / "0001-beyond.patch", BEYOND)
        policy = self.tree / "system/sepolicy/private"
        (policy / "c.te").write_text("old\nhand\n", encoding="utf-8")
        (policy / "c2.te").write_text("old2\nhand\n", encoding="utf-8")
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.apply_tree(self.root, str(self.tree), ["pz"], out=lambda _l: None)
        self.assertIn("modified before apply: M private/c.te", str(raised.exception))
        self.assertIn("(and 1 more)", str(raised.exception))

    def test_apply_is_idempotent(self):
        self.stack_run("apply_tree")
        out, _ = self.stack_run("apply_tree")
        self.assertIn("pc: the platform patches are already applied", out)

    def test_apply_is_quiet_without_the_policy(self):
        self.pp.apply_tree(self.root, str(self.root / "tree3"), ["pc"])

    def test_restore_is_quiet_before_the_first_sync(self):
        self.pp.restore_tree(self.root, str(self.root / "tree2"), ["pc"])

    def test_a_moved_state_is_refused_on_apply(self):
        self.stack_run("apply_tree")
        policy = self.tree / "system/sepolicy"
        (policy / "private/a.te").write_text("drifted\n", encoding="utf-8")
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.apply_tree(self.root, str(self.tree), ["pc"])
        self.assertIn("moved", str(raised.exception))
        self.assertIn("restore first", str(raised.exception))

    def test_a_module_filter_selects_its_set(self):
        other = self.root / "modules/pd/platform-patches"
        other.mkdir(parents=True)
        write_patch(other / "0001-x.patch", MODIFY)
        buf = io.StringIO()
        self.pp.check(self.root, ["pd"], out=buf.write)
        self.assertIn("pd: 1 platform patch(es)", buf.getvalue())
        out, _ = self.stack_run("apply_tree")
        self.assertIn("pc: 2 platform patch(es) applied", out)

    def test_an_unknown_module_is_refused(self):
        with self.assertRaises(self.pp.patchset.projects.ProjectError) as raised:
            self.pp.selected(self.root, ["nope"])
        self.assertIn("no module directory named nope", str(raised.exception))
        _, code = self.run_tool_here("check", "--module", "nope")
        self.assertEqual(code, 2)

    def test_a_bad_patch_file_is_refused(self):
        sets = self.root / "modules/pe/platform-patches"
        sets.mkdir(parents=True)
        (sets / "september.patch").write_text(
            "\n".join(MODIFY) + "\n", encoding="utf-8"
        )
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.patch_files(sets)
        self.assertIn("NNNN-", str(raised.exception))

    def test_an_empty_set_is_refused(self):
        sets = self.root / "modules/pf/platform-patches"
        sets.mkdir(parents=True)
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.patch_files(sets)
        self.assertIn("empty", str(raised.exception))

    def test_a_missing_set_is_refused_when_read_directly(self):
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.patch_files(self.root / "modules/absent/platform-patches")
        self.assertIn("no platform patch directory", str(raised.exception))

    def test_a_stray_entry_and_a_symlink_are_refused(self):
        sets = self.root / "modules/pg/platform-patches"
        sets.mkdir(parents=True)
        write_patch(sets / "0001-x.patch", MODIFY)
        (sets / "notes.txt").write_text("x\n", encoding="utf-8")
        os.symlink(sets / "0001-x.patch", sets / "0002-y.patch")
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.patch_files(sets)
        self.assertIn("not a .patch file", str(raised.exception))
        self.assertIn("not a regular file", str(raised.exception))

    def test_verify_reports_the_state(self):
        problems1 = []
        self.pp.verify(self.root, str(self.tree), ["pc"], problems1)
        self.assertIn("platform patches off", " ".join(problems1))
        self.stack_run("apply_tree")
        problems2 = []
        self.pp.verify(self.root, str(self.tree), ["pc"], problems2)
        self.assertEqual(problems2, [])

    def test_verify_is_quiet_without_the_policy(self):
        stripped = self.root / "tree4"
        stripped.mkdir()
        problems = []
        self.pp.verify(self.root, str(stripped), ["pc"], problems)
        self.assertEqual(problems, [])

    def test_verify_refuses_a_policy_that_is_not_a_checkout(self):
        import shutil

        shutil.rmtree(self.tree / "system/sepolicy/.git")
        problems = []
        self.pp.verify(self.root, str(self.tree), ["pc"], problems)
        self.assertIn("not a git checkout", "\n".join(problems))

    def test_restore_is_quiet_without_a_checkout(self):
        plain = self.root / "tree5"
        (plain / "system/sepolicy").mkdir(parents=True)
        self.pp.restore_tree(self.root, str(plain), ["pc"])

    def test_apply_of_a_setless_module_is_quiet(self):
        (self.root / "modules/quiet").mkdir(parents=True, exist_ok=True)
        self.pp.apply_tree(self.root, str(self.tree), ["quiet"])

    def test_the_cli_commands_read_a_policyless_tree(self):
        out, code = self.run_tool_here("restore", str(self.root / "tree2"))
        self.assertEqual((code, out), (0, ""))
        out, code = self.run_tool_here("apply", str(self.root / "tree3"))
        self.assertEqual((code, out), (0, ""))
        error = self.error_stream_text("status", str(self.root / "tree2"))
        self.assertIn("no system/sepolicy", error)

    def test_states_without_a_filter_read_every_set(self):
        self.stack_run("apply_tree")
        self.assertEqual(self.pp.states(self.root, str(self.tree)), {"pc": "applied"})

    def test_an_argument_refusal_without_a_code_scores_zero(self):
        with mock.patch.object(self.pp, "main", side_effect=SystemExit(None)):
            _, _, code = self.cli("anything")
        self.assertEqual(code, 0)

    def test_the_cli_paths_of_apply_restore_and_status(self):
        """The CLI dispatch of every command, on a tree built afresh."""
        import subprocess

        fresh = self.root / "tree-cli"
        policy = fresh / "system/sepolicy"
        policy.mkdir(parents=True)
        (policy / "private").mkdir()
        subprocess.run(["git", "init", "-q"], check=False, cwd=policy)
        (policy / "private/a.te").write_text("first\nlast2\n", encoding="utf-8")
        (policy / "private/c.te").write_text("old\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"], check=True, capture_output=True, cwd=policy
        )
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@l", "commit", "-qm", "x"],
            check=True,
            capture_output=True,
            cwd=policy,
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.pp.main(["apply", str(fresh)]), 0)
        self.assertIn("pc: 2 platform patch(es) applied", out.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.pp.main(["status", str(fresh)]), 0)
        self.assertIn("pc: applied", buf.getvalue())
        shutil.rmtree(fresh / "system/sepolicy/.git")
        error = self.error_stream_text("status", str(fresh))
        self.assertIn("not a git checkout", error)
        out, code = self.run_tool_here("restore", str(fresh))
        self.assertEqual((code, out), (0, ""))

    def test_a_stack_without_the_set_is_empty_for_every_command(self):
        quiet = self.root / "modules/quiet"
        quiet.mkdir(parents=True, exist_ok=True)
        (quiet / "README.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.pp.states(self.root, str(self.tree), ["quiet"]), {})
        self.pp.restore_tree(self.root, str(self.root / "tree2a"), ["quiet"])
        self.pp.apply_tree(self.root, str(self.root / "tree3a"), ["quiet"])
        buf = io.StringIO()
        self.pp.check(self.root, ["quiet"], out=buf.write)
        self.assertEqual(buf.getvalue(), "")

    def test_states_refuses_a_tree_without_the_policy(self):
        with self.assertRaises(self.pp.patchset.CheckError) as raised:
            self.pp.states(self.root, str(self.root / "tree-states"), ["pc"])
        self.assertIn("no system/sepolicy", str(raised.exception))

    def test_restore_returns_on_a_policy_that_is_not_a_checkout(self):
        plain = self.root / "tree-plain"
        (plain / "system/sepolicy").mkdir(parents=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.pp.restore_tree(self.root, str(plain), ["pc"], out=out.write)
        self.assertEqual(out.getvalue(), "")

    def test_entry_point(self):
        """__main__ dispatches to main and exits with its status."""
        argv = ["platform_patches.py", "check"]
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as exited,
        ):
            runpy.run_path(str(ROOT / "tools/platform_patches.py"), run_name="__main__")
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("linux: 9 platform patch(es)", out.getvalue())
