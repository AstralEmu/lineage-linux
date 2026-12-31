# SPDX-License-Identifier: Apache-2.0
"""The patch applier must refuse every drift, and leave a checkout as it found it."""

import contextlib
import importlib.util
import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_legacy_contract_reads_the_tree_top_patches_directory(self):
        saved = patchset.ROOT
        self.addCleanup(setattr, patchset, "ROOT", saved)
        patchset.ROOT = self.tmp
        contract = projects.load(self.contract)
        sets, problems = patchset.all_sets(contract, self.contract)
        self.assertEqual((sorted(sets), problems), (["Demo"], []))

    def run_any_tool(self, command, contract, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = patchset.main([command, "--contract", str(contract), *args])
        return code, out.getvalue(), err.getvalue()

    def add_patch_at(self, base, name, target, old, new, directory="Demo"):
        body = (
            f"diff --git a/{target} b/{target}\n--- a/{target}\n+++ b/{target}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n"
        )
        destination = base / directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")

    def test_a_legacy_contract_reads_the_patches_of_its_own_repository(self):
        saved = patchset.ROOT
        self.addCleanup(setattr, patchset, "ROOT", saved)
        patchset.ROOT = self.tmp
        repo = self.tmp / "repo"
        repo.mkdir()
        sources = json.loads(self.contract.read_text(encoding="utf-8"))["sources"]
        contract = repo / "contract.json"
        contract.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        self.add_patch_at(
            repo / "patches", "0002-from-the-repo.patch", "change.txt", "one", "two"
        )
        sets, problems = patchset.all_sets(projects.load(str(contract)), contract)
        self.assertEqual(
            [patch.name for patch in sets["Demo"]], ["0002-from-the-repo.patch"]
        )
        self.assertEqual(problems, [])

    def test_a_contract_in_the_contract_directory_reads_the_top_patches(self):
        saved = patchset.ROOT
        self.addCleanup(setattr, patchset, "ROOT", saved)
        patchset.ROOT = self.tmp
        repo = self.tmp / "contract-top"
        (repo / "contract").mkdir(parents=True)
        sources = json.loads(self.contract.read_text(encoding="utf-8"))["sources"]
        contract = repo / "contract" / "interfaces.json"
        contract.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        self.add_patch_at(
            repo / "patches",
            "0003-from-the-contract-top.patch",
            "change.txt",
            "one",
            "two",
        )
        sets, problems = patchset.all_sets(projects.load(str(contract)), contract)
        self.assertEqual(
            [patch.name for patch in sets["Demo"]],
            ["0003-from-the-contract-top.patch"],
        )
        self.assertEqual(problems, [])

    def test_a_legacy_contract_is_refused_without_patches_of_its_repository(self):
        saved = patchset.ROOT
        self.addCleanup(setattr, patchset, "ROOT", saved)
        patchset.ROOT = self.tmp
        self.add_patch("0001-odd.patch", "change.txt", "one", "two", directory="Odd")
        repo = self.tmp / "foreign"
        repo.mkdir()
        sources = json.loads(self.contract.read_text(encoding="utf-8"))["sources"]
        contract = repo / "contract.json"
        contract.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        code, _, err = self.run_any_tool("check", contract)
        self.assertEqual(code, 2)
        self.assertIn("no modules declared; pass --patches DIR", err)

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

    def test_a_dependent_set_is_judged_as_a_whole(self):
        # 0002 edits the line 0001 wrote: alone it cannot apply to the base, so a
        # per-patch check called the clean checkout moved. The set is ordered.
        self.add_patch("0002-change-again.patch", "change.txt", "two", "three")
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("0 restored, 2 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0002-change-again.patch: not applied", out)
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "three\n")
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0002-change-again.patch: applied", out)
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 restored, 0 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "status", "--porcelain"), ""
        )

    def test_status_shows_a_partially_applied_dependent_set(self):
        self.add_patch("0002-change-again.patch", "change.txt", "two", "three")
        self.run_tool("restore", "--cache", self.cache())
        self.git(
            f"{self.cache()}/Demo",
            "apply",
            str(self.patches / "Demo" / "0001-change.patch"),
        )
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0001-change.patch: applied", out)
        self.assertIn("0002-change-again.patch: not applied", out)

    def test_restore_takes_off_a_dependent_set_applied_in_part(self):
        self.add_patch("0002-change-again.patch", "change.txt", "two", "three")
        self.run_tool("restore", "--cache", self.cache())
        self.git(
            f"{self.cache()}/Demo",
            "apply",
            str(self.patches / "Demo" / "0001-change.patch"),
        )
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 restored, 1 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")

    def test_restore_takes_off_the_applied_prefix_before_a_dependent_patch(self):
        # A runner tree keeps the patches of the previous pin (0001); the new set adds
        # 0002 and 0003, and 0003 edits the line 0002 wrote. While 0002 is absent, 0003
        # applies neither forward nor reversed, so it was reported as a moved checkout.
        self.add_patch("0002-change-again.patch", "change.txt", "two", "three")
        self.add_patch("0003-change-last.patch", "change.txt", "three", "four")
        self.run_tool("restore", "--cache", self.cache())
        self.git(
            f"{self.cache()}/Demo",
            "apply",
            str(self.patches / "Demo" / "0001-change.patch"),
        )
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 restored, 2 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "status", "--porcelain"), ""
        )

    def test_restore_takes_off_a_set_that_gained_a_patch_in_its_middle(self):
        # A pin bump can add a patch that sorts between two patches the tree already
        # carries (duplicate numbers in PcTerminal): the applied set has a hole.
        self.add_patch("0003-change-again.patch", "change.txt", "two", "three")
        self.run_tool("restore", "--cache", self.cache())
        for name in ("0001-change.patch", "0003-change-again.patch"):
            self.git(f"{self.cache()}/Demo", "apply", str(self.patches / "Demo" / name))
        self.add_patch("0002-inserted.patch", "other.txt", "x", "y")
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 restored, 1 already off", out)
        self.assertEqual(
            self.git(self.tmp / "cache" / "Demo", "status", "--porcelain"), ""
        )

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

    # -- layout and error paths ------------------------------------------------
    def test_an_empty_patch_is_refused(self):
        (self.patches / "Demo" / "0002-empty.patch").write_bytes(b"")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("the file is empty", err)

    def test_a_crlf_patch_is_refused(self):
        (self.patches / "Demo" / "0002-crlf.patch").write_bytes(
            b"diff --git a/x b/x\r\n--- a/x\r\n+++ b/x\r\n@@ -1 +1 @@\r\n-a\r\n+b\r\n"
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("CRLF line endings", err)

    def test_a_patch_without_a_diff_header_is_refused(self):
        (self.patches / "Demo" / "0002-header.patch").write_text(
            "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", encoding="utf-8"
        )
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn('no "diff --git" header', err)

    def test_a_new_file_patch_is_accepted(self):
        (self.patches / "Demo" / "0002-new.patch").write_text(
            "diff --git a/new.txt b/new.txt\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+hello\n",
            encoding="utf-8",
        )
        code, out, err = self.run_tool("check")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 patch(es)", out)

    def test_a_symlinked_set_is_refused(self):
        (self.patches / "Link").symlink_to(self.patches / "Demo")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("Link: a patch set is a directory, not a link", err)

    def test_a_hidden_entry_is_refused(self):
        (self.patches / ".hidden").write_text("x\n", encoding="utf-8")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn(".hidden: a hidden entry is not a patch set", err)

    def test_a_non_patch_file_in_a_set_is_refused(self):
        (self.patches / "Demo" / "README.md").write_text("x\n", encoding="utf-8")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("Demo/README.md: not a .patch file", err)

    def test_a_symlinked_patch_is_refused(self):
        link = self.patches / "Demo" / "0002-link.patch"
        link.symlink_to(self.patches / "Demo" / "0001-change.patch")
        code, _, err = self.run_tool("check")
        self.assertEqual(code, 1)
        self.assertIn("Demo/0002-link.patch: not a regular file", err)

    def test_a_missing_patch_directory_is_refused(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = patchset.main(
                [
                    "check",
                    "--contract",
                    str(self.contract),
                    "--patches",
                    str(self.tmp / "absent"),
                ]
            )
        self.assertEqual(code, 2)
        self.assertIn("no patch directory", err.getvalue())

    def test_a_contract_source_without_a_patch_set_is_refused(self):
        self.write_contract(
            {
                "Demo": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "packages/apps/Demo",
                },
                "Spare": {
                    "url": str(self.origin),
                    "commit": self.commit,
                    "path": "a/Spare",
                },
            }
        )
        code, _, err = self.run_tool(
            "apply", "--cache", self.cache(), "--source", "Spare"
        )
        self.assertEqual(code, 2)
        self.assertIn("no patch set for Spare", err)

    def test_git_ok_reports_a_failure(self):
        notrepo = self.tmp / "notrepo"
        notrepo.mkdir()
        with self.assertRaises(patchset.projects.ProjectError) as caught:
            patchset.git_ok("rev-parse", "HEAD", cwd=str(notrepo))
        self.assertIn(f"git rev-parse HEAD in {notrepo}", str(caught.exception))
        with self.assertRaises(patchset.projects.ProjectError) as caught:
            patchset.git_ok("rev-parse", "--verify", "refs/heads/__no_such_ref__")
        self.assertIn("git rev-parse --verify", str(caught.exception))

    def test_a_cache_checkout_at_another_commit_is_refused(self):
        demo = self.tmp / "cache" / "Demo"
        demo.parent.mkdir(parents=True)
        subprocess.run([*GIT, "clone", "-q", str(self.origin), str(demo)], check=True)
        (demo / "other.txt").write_text("changed\n", encoding="utf-8")
        self.git(demo, "commit", "-qam", "moved")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("not at the pin", err)

    def test_a_tree_project_missing_its_path_is_refused(self):
        code, _, err = self.run_tool("apply", "--tree", str(self.tmp / "missing-tree"))
        self.assertEqual(code, 2)
        self.assertIn("is missing from the tree", err)

    def test_a_tree_project_that_is_not_a_checkout_is_refused(self):
        tree = self.tmp / "tree"
        (tree / "packages/apps/Demo").mkdir(parents=True)
        code, _, err = self.run_tool("apply", "--tree", str(tree))
        self.assertEqual(code, 2)
        self.assertIn("not a git checkout (Demo)", err)

    def test_require_clean_reports_a_git_failure(self):
        notrepo = self.tmp / "notrepo"
        notrepo.mkdir()
        with self.assertRaises(patchset.projects.ProjectError) as caught:
            patchset.require_clean(
                notrepo, "apply", [self.patches / "Demo" / "0001-change.patch"]
            )
        self.assertIn("cannot read the working tree status", str(caught.exception))

    def test_a_rollback_failure_is_reported(self):
        patch = self.patches / "Demo" / "0001-change.patch"
        with (
            mock.patch.object(patchset, "git", return_value=(1, "", "boom")),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.rollback(self.tmp, [patch])
        self.assertIn("the rollback failed", str(caught.exception))

    def test_a_git_apply_failure_after_check_is_reported(self):
        patch = self.patches / "Demo" / "0001-change.patch"

        def fake(*args, cwd=None):
            if args[:2] == ("apply", "--check"):
                return (0, "", "")
            return (1, "", "boom")

        with (
            mock.patch.object(patchset, "git", side_effect=fake),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.apply_set(self.tmp, [patch])
        self.assertIn("git apply failed", str(caught.exception))

    def test_patches_that_change_nothing_are_refused(self):
        self.add_patch("0002-revert.patch", "change.txt", "two", "one")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("the patches changed nothing", err)

    def test_a_restore_failure_is_reported(self):
        patch = self.patches / "Demo" / "0001-change.patch"
        answers = [(0, "", ""), (1, "", "boom")]
        with (
            mock.patch.object(patchset, "git", side_effect=answers),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(self.tmp, [patch])
        self.assertIn("git apply -R failed", str(caught.exception))

    def test_a_restore_failure_in_the_partial_fallback_is_reported(self):
        patch = self.patches / "Demo" / "0001-change.patch"
        answers = [(1, "", ""), (1, "", ""), (0, "", ""), (1, "", "boom")]
        with (
            mock.patch.object(patchset, "git", side_effect=answers),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(self.tmp, [patch, patch])
        self.assertIn("git apply -R failed", str(caught.exception))

    def test_restore_refuses_a_change_left_in_a_patched_file(self):
        patch = self.patches / "Demo" / "0001-change.patch"
        answers = [(0, "", ""), (0, "", ""), (0, " M change.txt\n", "")]
        with (
            mock.patch.object(patchset, "git", side_effect=answers),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(self.tmp, [patch])
        self.assertIn("changes remain after the restore", str(caught.exception))

    # A repository can be patched by two tools (the Astraloid branding patches and
    # the Linux launcher patch share frameworks/base): a change in a file this set
    # does not patch belongs to the other tool and is neither refused nor touched.
    def test_restore_leaves_a_change_outside_the_patched_files(self):
        self.run_tool("apply", "--cache", self.cache())
        other = self.tmp / "cache" / "Demo" / "other.txt"
        other.write_text("changed\n", encoding="utf-8")
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 restored, 0 already off", out)
        self.assertEqual(other.read_text(encoding="utf-8"), "changed\n")
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")

    def test_apply_tolerates_a_change_outside_the_patched_files(self):
        other = self.tmp / "cache" / "Demo" / "other.txt"
        other.parent.mkdir(parents=True, exist_ok=True)
        self.run_tool("restore", "--cache", self.cache())
        other.write_text("changed\n", encoding="utf-8")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "two\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "changed\n")

    def test_status_reports_a_patch_that_matches_neither_side(self):
        self.run_tool("apply", "--cache", self.cache())
        self.cached_file().write_text("weird\n", encoding="utf-8")
        code, out, _ = self.run_tool("status", "--cache", self.cache())
        self.assertEqual(code, 0)
        self.assertIn("0001-change.patch: does not match", out)

    def test_layout_problems_block_apply(self):
        (self.patches / "stray.patch").write_text("x\n", encoding="utf-8")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual(code, 2)
        self.assertIn("loose patch", err)
        self.assertIn("the layout is unusable; run check", err)

    def test_list_prints_every_set_and_patch(self):
        code, out, err = self.run_tool("list")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Demo {self.commit}", out)
        self.assertIn("  0001-change.patch", out)

    def test_the_cli_entry_point_runs_main(self):
        argv = [
            "patchset.py",
            "list",
            "--contract",
            str(self.contract),
            "--patches",
            str(self.patches),
        ]
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(TOOLS / "patchset.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("0001-change.patch", out.getvalue())

    def record_dir(self, project):
        return (
            Path(self.git(project, "rev-parse", "--absolute-git-dir"))
            / "patchsets"
            / "Demo"
        )

    def test_the_apply_records_its_patches_and_the_restore_reverses_the_record(self):
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        record = self.record_dir(self.tmp / "cache" / "Demo")
        self.assertEqual(
            [patch.name for patch in sorted(record.iterdir())], ["0001-change.patch"]
        )
        # A new pin moves and rewrites the set: the record still describes what
        # the checkout holds, so the restore uses it instead of the set.
        self.add_patch("0001-change.patch", "change.txt", "one", "other")
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 restored, 0 already off", out)
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")
        self.assertFalse(record.exists())
        code, out, _ = self.run_tool("restore", "--cache", self.cache())
        self.assertIn("0 restored, 1 already off", out)

    def test_the_record_survives_a_renamed_and_rewritten_patch(self):
        self.run_tool("apply", "--cache", self.cache())
        moved = self.patches / "Demo" / "0002-moved.patch"
        (self.patches / "Demo" / "0001-change.patch").rename(moved)
        self.add_patch("0002-moved.patch", "change.txt", "two", "three")
        code, _, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.cached_file().read_text(encoding="utf-8"), "one\n")

    def test_a_stale_record_is_dropped_when_the_set_is_off(self):
        self.run_tool("apply", "--cache", self.cache())
        record = self.record_dir(self.tmp / "cache" / "Demo")
        self.assertTrue(record.exists())
        self.git(self.tmp / "cache" / "Demo", "checkout", "--", ".")
        code, out, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertIn("0 restored, 1 already off", out)
        self.assertFalse(record.exists())

    def test_a_record_stays_behind_on_a_refused_restore(self):
        self.run_tool("apply", "--cache", self.cache())
        record = self.record_dir(self.tmp / "cache" / "Demo")
        self.cached_file().write_text("weird\n", encoding="utf-8")
        code, _, err = self.run_tool("restore", "--cache", self.cache())
        self.assertEqual(code, 1)
        self.assertIn("holds neither side", err)
        self.assertEqual(
            [patch.name for patch in sorted(record.iterdir())], ["0001-change.patch"]
        )

    def test_a_recorded_set_that_checks_but_fails_to_reverse_is_reported(self):
        repo = self.tmp / "realrepo"
        repo.mkdir()
        self.git(repo, "init", "-q")
        record = repo / ".git" / "patchsets" / "Demo"
        record.mkdir(parents=True)
        (record / "0001-change.patch").write_text("x\n", encoding="utf-8")
        answers = [(0, str(repo / ".git"), ""), (0, "", ""), (1, "", "boom")]
        with (
            mock.patch.object(patchset, "git", side_effect=answers),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(repo, [], "Demo")
        self.assertIn("the recorded set failed to reverse", str(caught.exception))

    def test_changes_left_in_a_recorded_file_are_refused(self):
        repo = self.tmp / "realrepo"
        repo.mkdir()
        self.git(repo, "init", "-q")
        record = repo / ".git" / "patchsets" / "Demo"
        record.mkdir(parents=True)
        (record / "0001-other.patch").write_text("y\n", encoding="utf-8")
        self.add_patch("0001-other.patch", "other.txt", "x", "y")
        answers = [
            (0, str(repo / ".git"), ""),
            (0, "", ""),
            (0, "", ""),
            (0, " M change.txt\n", ""),
        ]
        with (
            mock.patch.object(patchset, "git", side_effect=answers),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(
                repo, [self.patches / "Demo" / "0001-other.patch"], "Demo"
            )
        self.assertIn("changes remain after the restore", str(caught.exception))
        self.assertTrue((record / "0001-other.patch").exists())

    def creating_chain(self):
        """A repository given two patches: the first creates a file, the second edits it."""
        repo = self.tmp / "chainrepo"
        repo.mkdir()
        self.git(repo, "init", "-q")
        first = self.tmp / "0001-create.patch"
        first.write_text(
            "diff --git a/new.c b/new.c\nnew file mode 100644\n--- /dev/null\n"
            "+++ b/new.c\n@@ -0,0 +1 @@\n+one\n",
            encoding="utf-8",
        )
        second = self.tmp / "0002-edit.patch"
        second.write_text(
            "diff --git a/new.c b/new.c\n--- a/new.c\n+++ b/new.c\n"
            "@@ -1 +1 @@\n-one\n+two\n",
            encoding="utf-8",
        )
        patchset.apply_set(repo, [first, second], "Demo")
        return repo, [first, second]

    def test_a_recorded_file_created_then_edited_is_fully_removed(self):
        repo, files = self.creating_chain()
        self.assertEqual(patchset.restore_set(repo, files, "Demo"), (2, 0))
        self.assertFalse((repo / "new.c").exists())

    def test_a_recorded_set_failing_midway_is_put_back(self):
        repo, files = self.creating_chain()
        real = patchset.git

        def fail_first(*args, cwd=None):
            if args[:2] == ("apply", "-R") and args[-1] == str(recorded[0]):
                return (1, "", "boom")
            return real(*args, cwd=cwd)

        recorded = patchset.recorded(repo, "Demo")
        with (
            mock.patch.object(patchset, "git", side_effect=fail_first),
            self.assertRaises(patchset.CheckError) as caught,
        ):
            patchset.restore_set(repo, files, "Demo")
        self.assertIn("the recorded set failed to reverse", str(caught.exception))
        self.assertEqual((repo / "new.c").read_text(encoding="utf-8"), "two\n")

    def test_a_new_apply_replaces_the_whole_record(self):
        self.run_tool("apply", "--cache", self.cache())
        record = self.record_dir(self.tmp / "cache" / "Demo")
        (record / "9999-stale.patch").write_text("z\n", encoding="utf-8")
        self.git(self.tmp / "cache" / "Demo", "checkout", "--", ".")
        code, _, err = self.run_tool("apply", "--cache", self.cache())
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            [patch.name for patch in sorted(record.iterdir())], ["0001-change.patch"]
        )

    def test_the_record_reaches_a_separated_git_directory(self):
        tree = self.tmp / "tree"
        project = tree / "packages" / "apps" / "Demo"
        project.mkdir(parents=True)
        other = self.tmp / "elsewhere"
        self.git(project, "init", "-q", "--separate-git-dir", str(other))
        self.git(project, "fetch", "-q", str(self.origin), self.commit)
        self.git(project, "checkout", "-q", "FETCH_HEAD")
        code, _, err = self.run_tool("apply", "--tree", str(tree))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue((other / "patchsets" / "Demo" / "0001-change.patch").exists())
        self.add_patch("0001-change.patch", "change.txt", "one", "other")
        code, _, err = self.run_tool("restore", "--tree", str(tree))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((project / "change.txt").read_text(encoding="utf-8"), "one\n")
        self.assertFalse((other / "patchsets" / "Demo").exists())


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
                "modules",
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
                ]
            )
        self.assertEqual((code, err.getvalue()), (0, ""))


class PcWaylandVulkanPlatformTest(unittest.TestCase):
    """vulkan.h hides the Android types unless the module selects the platform."""

    def test_android_vulkan_types_have_their_platform_define(self) -> None:
        patches = ROOT / "modules" / "linux" / "patches" / "PcWayland"
        text = "".join(
            path.read_text(encoding="utf-8") for path in sorted(patches.glob("*.patch"))
        )
        self.assertIn("VkImportAndroidHardwareBufferInfoANDROID", text)
        self.assertIn('+        "-DVK_USE_PLATFORM_ANDROID_KHR",', text)
