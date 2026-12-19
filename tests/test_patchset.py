# SPDX-License-Identifier: Apache-2.0
"""The patch applier must refuse every drift, and leave a checkout as it found it."""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("patchset", TOOLS / "patchset.py")
assert SPEC is not None and SPEC.loader is not None
patchset = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(patchset)
PROJECTS = importlib.util.spec_from_file_location("projects", TOOLS / "projects.py")
assert PROJECTS is not None and PROJECTS.loader is not None
projects = importlib.util.module_from_spec(PROJECTS)
PROJECTS.loader.exec_module(projects)

GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "init.defaultBranch=main",
]


class PatchsetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.origin = self.tmp / "origin"
        self.origin.mkdir()
        self.git(self.origin, "init", "-q")
        (self.origin / "change.txt").write_text("one\n", encoding="utf-8")
        (self.origin / "other.txt").write_text("x\n", encoding="utf-8")
        self.git(self.origin, "add", ".")
        self.git(self.origin, "commit", "-qm", "base")
        self.commit = self.git(self.origin, "rev-parse", "HEAD")
        self.contract = self.tmp / "contract.json"
        self.write_contract(
            {
                "Demo": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "packages/apps/Demo",
                }
            }
        )
        self.patches = self.tmp / "patches"
        (self.patches / "Demo").mkdir(parents=True)
        self.add_patch("0001-change.patch", "change.txt", "one", "two")

    def git(self, repo, *args):
        return subprocess.run(
            [*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def write_contract(self, sources):
        self.contract.write_text(json.dumps({"sources": sources}), encoding="utf-8")

    def add_patch(self, name, target, old, new, directory="Demo"):
        body = (
            f"diff --git a/{target} b/{target}\n--- a/{target}\n+++ b/{target}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n"
        )
        destination = self.patches / directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")

    def run_tool(self, command, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = patchset.main(
                [
                    command,
                    "--contract",
                    str(self.contract),
                    "--patches",
                    str(self.patches),
                    *args,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def cache(self):
        return str(self.tmp / "cache")

    def cached_file(self):
        return self.tmp / "cache" / "Demo" / "change.txt"

    # -- check -----------------------------------------------------------------
    def test_check_accepts_a_valid_set(self):
        code, out, err = self.run_tool("check")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("check: 1 patch set(s), 1 patch(es), 1 project(s)", out)

    def test_a_loose_patch_is_refused(self):
        self.add_patch("0002-loose.patch", "other.txt", "x", "y", directory=".")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("a loose patch; it belongs in patches/<source>/", err)

    def test_a_set_without_a_contract_source_is_refused(self):
        self.add_patch("0001-other.patch", "other.txt", "x", "y", directory="Other")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("Other: no source of this name in the contract", err)

    def test_an_empty_set_is_refused(self):
        self.write_contract(
            {
                "Demo": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "a/Demo",
                },
                "Spare": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "a/Spare",
                },
            }
        )
        (self.patches / "Spare").mkdir()
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("Spare: the patch set is empty", err)

    def test_a_name_without_the_order_prefix_is_refused(self):
        self.add_patch("change.patch", "other.txt", "x", "y")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("the name must be NNNN-<slug>.patch", err)

    def test_a_truncated_patch_is_refused(self):
        patch = self.patches / "Demo" / "0001-change.patch"
        patch.write_bytes(patch.read_bytes().rstrip(b"\n"))
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("does not end with a newline", err)

    def test_a_patch_outside_the_project_is_refused(self):
        self.add_patch("0002-escape.patch", "../outside.txt", "x", "y")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("absolute or escaping path", err)

    def test_a_source_whose_path_escapes_the_tree_is_refused(self):
        self.write_contract(
            {
                "Demo": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "../Demo",
                }
            }
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 2)
        self.assertIn("not a relative path inside the tree", err)

    def test_a_url_with_credentials_is_refused(self):
        self.write_contract(
            {
                "Demo": {
                    "url": "https://user:token@example.invalid/repo.git",
                    "commit": self.commit,
                    "path": "a/Demo",
                }
            }
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 2)
        self.assertIn("carries credentials", err)

    # -- apply -----------------------------------------------------------------
    def test_apply_fetches_the_pin_and_applies(self):
        code, out, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("applied 1 patch(es) on 1 project(s)", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "two\n")
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "rev-parse", "HEAD"), self.commit
        )

    def test_a_second_apply_refuses_a_modified_checkout(self):
        self.run_tool("apply", "--cache", self.cache())
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("modified before apply", err)

    def test_a_stale_patch_names_itself_and_changes_nothing(self):
        self.add_patch("0002-stale.patch", "change.txt", "zero", "three")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("0002-stale.patch: does not apply", err)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "status", "--porcelain"), ""
        )

    def test_a_failed_set_rolls_back_what_it_applied(self):
        self.add_patch("0001-change.patch", "change.txt", "one", "two")
        self.add_patch("0002-stale.patch", "change.txt", "zero", "three")
        code, _, _ = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")

    # -- restore and status ----------------------------------------------------
    def test_restore_takes_the_patches_off_and_is_idempotent(self):
        self.run_tool("apply", "--cache", self.cache())
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 restored, 0 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "status", "--porcelain"), ""
        )
        code, out, _ = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0 restored, 1 already off", out)

    def test_restore_reports_a_checkout_that_moved(self):
        self.run_tool("apply", "--cache", self.cache())
        self.cached_file().write_text("other\n", encoding="utf-8")
        code, _, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("holds neither side of this patch", err)

    def test_status_names_each_state(self):
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0001-change.patch: not applied", out)
        self.run_tool("apply", "--cache", self.cache())
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0001-change.patch: applied", out)

    # -- tree mode -------------------------------------------------------------
    def clone_tree(self):
        tree = self.tmp / "tree"
        dest = tree / "packages/apps/Demo"
        dest.parent.mkdir(parents=True)
        subprocess.run([*GIT, "clone", "-q", str(self.origin), str(dest)], check=True)
        return tree, dest

    def test_tree_mode_patches_the_contract_path(self):
        tree, dest = self.clone_tree()
        code, out, err = self.run_tool("apply", "--tree", str(tree))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("applied 1 patch(es) on 1 project(s)", out)
        self.assertEqual((dest / "change.txt").read_text(encoding="utf-8"), "two\n")

    def test_tree_mode_refuses_a_moved_project(self):
        tree, dest = self.clone_tree()
        (dest / "other.txt").write_text("y\n", encoding="utf-8")
        self.git(dest, "commit", "-qam", "moved")
        code, _, err = self.run_tool("apply", "--tree", str(tree))
        self.assertEqual(code, 1)
        self.assertIn("not at the pin", err)
        code, _, err = self.run_tool("apply", "--tree", str(tree), "--any-revision")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((dest / "change.txt").read_text(encoding="utf-8"), "two\n")

    def test_tree_mode_needs_a_path_in_the_contract(self):
        self.write_contract({"Demo": {"url": str(self.origin), "commit": self.commit}})
        code, _, err = self.run_tool("apply", "--tree", str(self.tmp / "tree"))
        self.assertEqual(code, 2)
        self.assertIn("gives no path", err)

    def test_a_named_source_needs_a_patch_set(self):
        code, _, err = self.run_tool(
            "apply", "--cache", self.cache(), "--source", "Demo"
        )
        self.assertEqual(code, 0)
        code, _, err = self.run_tool(
            "apply", "--cache", self.cache(), "--source", "Nope"
        )
        self.assertEqual(code, 2)
        self.assertIn("no source named Nope", err)


class CommittedLayoutTest(unittest.TestCase):
    def test_the_committed_layout_is_valid(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name)
        listed = subprocess.run(
            [
                "git",
                "-C",
                str(ROOT),
                "ls-tree",
                "-r",
                "--name-only",
                "-z",
                "HEAD",
                "--",
                "contract",
                "patches",
            ],
            check=True,
            capture_output=True,
        ).stdout.split(b"\0")
        for raw in listed:
            if not raw:
                continue
            rel = raw.decode()
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(
                subprocess.run(
                    ["git", "-C", str(ROOT), "show", f"HEAD:{rel}"],
                    check=True,
                    capture_output=True,
                ).stdout
            )
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = patchset.main(
                [
                    "check",
                    "--contract",
                    str(dest / "contract/interfaces.json"),
                    "--patches",
                    str(dest / "patches"),
                ]
            )
        self.assertEqual((code, err.getvalue()), (0, ""))


if __name__ == "__main__":
    unittest.main()
