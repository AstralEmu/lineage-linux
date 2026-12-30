# SPDX-License-Identifier: Apache-2.0
"""The dev-flow alignment of this repository: the tk workflow runs the gate,
merges a green ticket branch into flow on by default, pinned to the tested
commit, and its concurrency group never collides with another workflow."""

import json
import re
import stat
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"
TK_WORKFLOW = WORKFLOWS / "tk.yml"
GATE_JOBS = ("rules", "lint", "test", "audit", "e2e")
BRANCH_PREFIXES = (
    "feature/",
    "fix/",
    "chore/",
    "refactor/",
    "docs/",
    "infra/",
)


def job_block(text, name):
    """The lines of one job of a workflow, from its header to the next job."""
    lines = text.splitlines(keepends=True)
    header = f"  {name}:\n"
    start = next(i for i, line in enumerate(lines) if line == header)
    out = []
    for line in lines[start:]:
        if out and line.startswith("  ") and not line.startswith("   "):
            break
        out.append(line)
    return "".join(out)


def concurrency_group(text):
    """The top-level concurrency group expression of a workflow, or None."""
    lines = text.splitlines()
    if "concurrency:" not in lines:
        return None
    for line in lines[lines.index("concurrency:") + 1 :]:
        if line and not line.startswith(" "):
            break
        match = re.match(r"^  group:\s*(.+?)\s*$", line)
        if match:
            return match.group(1)
    return None


def colliding_groups(directory):
    """{group: [workflow names]}: the literal concurrency groups shared by
    two or more workflows. A group carrying github.workflow is the workflow's
    own name, so it is never listed."""
    seen = {}
    for path in sorted(Path(directory).glob("*.yml")):
        group = concurrency_group(path.read_text(encoding="utf-8"))
        if group is None or "github.workflow" in group:
            continue
        seen.setdefault(group, []).append(path.name)
    return {g: names for g, names in seen.items() if len(names) > 1}


class HelperTest(unittest.TestCase):
    def test_concurrency_group_forms(self):
        self.assertIsNone(concurrency_group("name: x\njobs:\n"))
        self.assertEqual(
            concurrency_group("concurrency:\n  group: rom\n  cancel: 1\n"),
            "rom",
        )
        self.assertIsNone(concurrency_group("concurrency:\n  cancel: 1\n"))
        self.assertIsNone(concurrency_group("concurrency:\n  cancel: 1\nname: y\n"))

    def test_job_block_stops_at_the_next_job(self):
        text = "jobs:\n  a:\n    x: 1\n      y: 2\n  b:\n    z: 3\n"
        self.assertEqual(job_block(text, "a"), "  a:\n    x: 1\n      y: 2\n")
        self.assertEqual(job_block(text, "b"), "  b:\n    z: 3\n")


class ConcurrencyTest(unittest.TestCase):
    def test_repository_workflow_groups_never_collide(self):
        self.assertEqual(colliding_groups(WORKFLOWS), {})

    def test_two_literal_groups_collide(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            text = "concurrency:\n  group: ci-x\n"
            for name in ("a.yml", "b.yml"):
                (base / name).write_text(text, encoding="utf-8")
            (base / "c.yml").write_text(
                "concurrency:\n  group: ${{ github.workflow }}-ci-x\n",
                encoding="utf-8",
            )
            self.assertEqual(colliding_groups(base), {"ci-x": ["a.yml", "b.yml"]})

    def test_tk_workflow_group_is_scoped_to_the_workflow(self):
        group = concurrency_group(TK_WORKFLOW.read_text(encoding="utf-8"))
        self.assertIsNotNone(group)
        self.assertIn("github.workflow", group or "")


class TkWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = TK_WORKFLOW.read_text(encoding="utf-8")
        cls.auto = job_block(cls.text, "auto-merge")

    def test_auto_merge_waits_for_every_gate_job(self):
        for job in GATE_JOBS:
            job_block(self.text, job)
        self.assertIn("needs: [rules, lint, test, audit, e2e]", self.auto)

    def test_auto_merge_is_on_by_default(self):
        self.assertIn("vars.TK_AUTO_MERGE != 'false'", self.auto)
        self.assertNotIn("vars.TK_AUTO_MERGE == 'true'", self.text)

    def test_auto_merge_runs_on_every_ticket_branch_push(self):
        self.assertIn("github.event_name == 'push'", self.auto)
        for prefix in BRANCH_PREFIXES:
            self.assertIn(f"startsWith(github.ref_name, '{prefix}')", self.auto)

    def test_auto_merge_runs_the_base_branch_tool(self):
        # The job holds contents:write: it must run the tk of flow, never the
        # copy the pushed branch carries.
        self.assertIn("persist-credentials: false", self.auto)
        self.assertIn("base=flow", self.auto)
        self.assertIn('git archive "origin/$base" .tk', self.auto)
        self.assertIn('"$TK" ci "$TK_REF" merge --sha "$TK_SHA"', self.auto)
        self.assertIn("TK_FORGE_TOKEN: ${{ secrets.GITHUB_TOKEN }}", self.auto)

    def test_every_checkout_persists_no_token(self):
        # The gate jobs run branch-controlled code with a read-only token: a
        # checkout that persists the token into .git/config hands it to that
        # code. No checkout of tk.yml keeps a credential (audit L61 4.2).
        checkouts = self.text.count("- uses: actions/checkout@")
        self.assertGreater(checkouts, 0)
        self.assertEqual(
            checkouts,
            self.text.count("persist-credentials: false"),
            "every actions/checkout of tk.yml must set persist-credentials: false",
        )

    def test_auto_merge_merges_the_tested_commit_pinned(self):
        # owner 2026-12-24 (tk-50528d): no pull request any more; the vendored tk
        # merges the tested sha straight into flow through the merges API, cites the
        # branch and the ticket in the merge commit, and deletes the branch.
        tk = (ROOT / ".tk/bin/tk").read_text(encoding="utf-8")
        self.assertIn('"/merges"', tk)
        self.assertIn('"commit_message": "Merge %s into %s (Ticket: %s)"', tk)
        self.assertIn('"base": WORK_BRANCH', tk)
        self.assertIn("git/refs/heads/", tk)
        self.assertIn("HTTP 409", tk)
        self.assertIn("APP_SETUP.md", tk)
        self.assertIn("delete_merged_branch", tk)
        self.assertIn("already contained in %s: nothing to merge", tk)

    def test_the_job_token_stays_read_only_outside_auto_merge(self):
        self.assertIn("permissions:\n  contents: read\n", self.text)
        self.assertIn("contents: write", self.auto)
        self.assertNotIn("pull-requests: write", self.auto)


class AlignedRepositoryTest(unittest.TestCase):
    def test_vendored_tk_is_executable(self):
        tk = ROOT / ".tk/bin/tk"
        self.assertTrue(tk.stat().st_mode & stat.S_IXUSR)
        self.assertTrue(tk.read_text(encoding="utf-8").startswith("#!"))

    def test_rulebook_and_makefile_gate_target_are_present(self):
        rules = (ROOT / "RULES.md").read_text(encoding="utf-8")
        self.assertTrue(rules.strip())
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("gate check:", makefile)
        self.assertIn("$(TK) gate", makefile)

    def test_installed_manifest_lists_the_aligned_files(self):
        manifest = json.loads((ROOT / ".tk/installed.json").read_text(encoding="utf-8"))
        for rel in (
            ".github/workflows/tk.yml",
            "Makefile",
            "RULES.md",
            ".tk/bin/tk",
            ".tk/tk/gate.py",
        ):
            self.assertIn(rel, manifest)
            self.assertTrue((ROOT / rel).is_file(), rel)
