# SPDX-License-Identifier: Apache-2.0
"""The checker must report every kind of drift, and the committed contract must load."""

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_checker():
    """The checker module, loaded from its file: tests import it like the CLI would."""
    spec = importlib.util.spec_from_file_location(
        "check_contract", ROOT / "tools/check_contract.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = load_checker()


class CheckerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.tree = self.tmp / "tree"
        self.tree.mkdir()
        (self.tree / "a.mk").write_text("socket = demo.sock\n", encoding="utf-8")
        self.contract = {
            "sources": {},
            "interfaces": [
                {
                    "id": "s",
                    "values": {"socket": "demo.sock"},
                    "evidence": [
                        {
                            "source": "tree",
                            "file": "a.mk",
                            "pattern": "^socket = {socket}$",
                        }
                    ],
                }
            ],
            "porting": [],
            "tree": [{"id": "gone", "file": "absent.kt", "present": False}],
        }

    def run_tool(self, *args):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps(self.contract), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = checker.main(["--contract", str(path), *args])
        return code, err.getvalue()

    def check_tree(self):
        return self.run_tool("tree", "--tree", str(self.tree))

    def test_matching_tree_passes(self):
        self.assertEqual(self.check_tree(), (0, ""))

    def test_changed_value_fails(self):
        (self.tree / "a.mk").write_text("socket = demoXsock\n", encoding="utf-8")
        code, err = self.check_tree()
        self.assertEqual(code, 1)
        self.assertIn("s: tree:a.mk: no match", err)

    def test_missing_file_fails(self):
        (self.tree / "a.mk").unlink()
        code, err = self.check_tree()
        self.assertEqual(code, 1)
        self.assertIn("file is missing", err)

    def test_unexpected_file_fails(self):
        (self.tree / "absent.kt").write_text("", encoding="utf-8")
        code, err = self.check_tree()
        self.assertEqual(code, 1)
        self.assertIn("expects it absent", err)

    def test_unproven_value_is_rejected(self):
        self.contract["interfaces"][0]["values"]["extra"] = "x"
        code, err = self.check_tree()
        self.assertEqual(code, 2)
        self.assertIn("never proven ['extra']", err)

    def test_mode_without_checks_fails(self):
        code, err = self.run_tool("upstream", "--cache", str(self.tmp / "cache"))
        self.assertEqual(code, 1)
        self.assertIn("no check for this mode", err)

    def pinned_source(self):
        repo = self.tmp / "origin"
        git = [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(repo),
        ]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "f").write_text("name=demo\n", encoding="utf-8")
        subprocess.run([*git, "add", "f"], check=True)
        subprocess.run([*git, "commit", "-qm", "f"], check=True)
        head = subprocess.run(
            [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
        self.contract["sources"] = {"up": {"url": str(repo), "commit": head}}
        self.contract["porting"] = [
            {"id": "p", "source": "up", "file": "f", "pattern": "demo"}
        ]

    def test_pinned_source_is_fetched_and_a_modified_checkout_refused(self):
        self.pinned_source()
        args = ("upstream", "--cache", str(self.tmp / "cache"))
        self.assertEqual(self.run_tool(*args), (0, ""))
        (self.tmp / "cache/up/f").write_text("name=other\n", encoding="utf-8")
        code, err = self.run_tool(*args)
        self.assertEqual(code, 2)
        self.assertIn("modified", err)

    def test_contract_that_cannot_be_read_is_rejected(self):
        path = self.tmp / "missing.json"
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = checker.main(
                ["--contract", str(path), "tree", "--tree", str(self.tree)]
            )
        self.assertEqual(code, 2)
        self.assertIn("FileNotFoundError", err.getvalue())

    def test_contract_missing_a_key_is_rejected(self):
        del self.contract["porting"]
        code, err = self.check_tree()
        self.assertEqual(code, 2)
        self.assertIn("KeyError", err)

    def test_unknown_source_is_rejected(self):
        self.contract["interfaces"][0]["evidence"].append(
            {"source": "nope", "file": "a.mk", "pattern": "x"}
        )
        code, err = self.check_tree()
        self.assertEqual(code, 2)
        self.assertIn("unknown source nope", err)

    def test_tree_entry_without_pattern_checks_presence_only(self):
        self.contract["tree"].append({"id": "present", "file": "a.mk"})
        self.assertEqual(self.check_tree(), (0, ""))

    def test_porting_of_another_source_is_ignored_in_tree_mode(self):
        self.contract["porting"] = [
            {"id": "p", "source": "up", "file": "f", "pattern": "demo"}
        ]
        self.assertEqual(self.check_tree(), (0, ""))

    def test_pin_that_is_not_the_head_is_rejected(self):
        self.pinned_source()
        branch = subprocess.run(
            [
                "git",
                "-C",
                str(self.tmp / "origin"),
                "rev-parse",
                "--abbrev-ref",
                "HEAD",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.contract["sources"]["up"]["commit"] = branch
        code, err = self.run_tool("upstream", "--cache", str(self.tmp / "cache-pin"))
        self.assertEqual(code, 2)
        self.assertIn("is not the pin", err)

    def test_git_failure_is_reported(self):
        self.contract["sources"] = {
            "up": {"url": str(self.tmp / "nowhere"), "commit": "0" * 40}
        }
        code, err = self.run_tool("upstream", "--cache", str(self.tmp / "cache-git"))
        self.assertEqual(code, 2)
        self.assertIn("git fetch", err)

    def test_committed_contract_loads(self):
        checker.load(ROOT / "contract/interfaces.json")
