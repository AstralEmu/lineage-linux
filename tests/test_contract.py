# SPDX-License-Identifier: Apache-2.0
"""The checker must report every kind of drift, and the committed contract must load."""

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
SPEC = importlib.util.spec_from_file_location(
    "check_contract", ROOT / "tools/check_contract.py"
)
assert SPEC is not None and SPEC.loader is not None
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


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

    def test_committed_contract_loads(self):
        checker.load(ROOT / "contract/interfaces.json")

    def test_an_unusable_contract_file_is_refused(self):
        with self.assertRaises(checker.ContractError):
            checker.load(self.tmp / "absent.json")
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(checker.ContractError):
            checker.load(bad)

    def test_an_unknown_evidence_source_is_refused(self):
        self.contract["interfaces"][0]["evidence"][0]["source"] = "nowhere"
        code, err = self.check_tree()
        self.assertEqual(code, 2)
        self.assertIn("unknown source nowhere", err)

    def test_a_porting_entry_of_another_source_is_ignored_in_tree_mode(self):
        self.contract["sources"] = {
            "up": {"url": "https://example.invalid/up", "commit": "a" * 40}
        }
        self.contract["porting"] = [
            {"id": "p", "source": "up", "file": "f", "pattern": "demo"}
        ]
        self.assertEqual(self.check_tree(), (0, ""))

    def test_a_checkout_at_another_commit_is_refused(self):
        self.pinned_source()
        args = ("upstream", "--cache", str(self.tmp / "cache"))
        self.assertEqual(self.run_tool(*args), (0, ""))
        self.contract["sources"]["up"]["commit"] = "0" * 40
        code, err = self.run_tool(*args)
        self.assertEqual(code, 2)
        self.assertIn("is not the pin", err)

    def test_a_failed_git_fetch_is_reported(self):
        self.contract["sources"] = {
            "up": {"url": str(self.tmp / "no-such-repo"), "commit": "0" * 40}
        }
        self.contract["porting"] = [
            {"id": "p", "source": "up", "file": "f", "pattern": "demo"}
        ]
        code, err = self.run_tool("upstream", "--cache", str(self.tmp / "cache"))
        self.assertEqual(code, 2)
        self.assertIn("git fetch", err)

    def test_the_cli_entry_point_runs_main(self):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps(self.contract), encoding="utf-8")
        argv = [
            "check_contract.py",
            "--contract",
            str(path),
            "tree",
            "--tree",
            str(self.tree),
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(ROOT / "tools/check_contract.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)


class ApkRepositoryTest(unittest.TestCase):
    """Audit L61 3.2: the apk repository trust root lives in the contract,
    next to the URL it serves; the sha256 pin is either the published key
    digest or still empty awaiting the first real publication (the Pages
    site did not exist when the pin was committed, so no digest could be
    honestly copied)."""

    @classmethod
    def setUpClass(cls):
        cls.contract = json.loads(
            (ROOT / "contract/interfaces.json").read_text(encoding="utf-8")
        )

    def entry(self):
        return self.contract["apk_repository"]

    def test_the_entry_exists(self):
        self.assertTrue(self.entry())

    def test_the_urls_are_https_pages_paths(self):
        entry = self.entry()
        self.assertTrue(
            entry["url"].startswith("https://astralemu.github.io/lineage-linux/apk/")
        )
        self.assertTrue(
            entry["key_url"].startswith(
                "https://astralemu.github.io/lineage-linux/apk/"
            )
        )

    def test_the_key_name_matches_the_signature_header(self):
        self.assertEqual(self.entry()["key"], "linux-android.rsa.pub")

    def test_the_pin_is_a_digest_or_the_pending_bootstrap(self):
        self.assertRegex(self.entry()["pubkey_sha256"], r"^([0-9a-f]{64})?$")

    def test_the_readme_documents_the_pin(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pubkey_sha256", readme)
        self.assertIn("linux-android.rsa.pub.sha256", readme)
