# SPDX-License-Identifier: Apache-2.0
"""The local manifest is generated from the contract, and CI refuses a stale one."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location(
    "local_manifest", TOOLS / "local_manifest.py"
)
assert SPEC is not None and SPEC.loader is not None
local_manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(local_manifest)

COMMIT = "a" * 40


class RenderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.contract = {
            "Zed": {
                "url": "https://github.com/owner/zed",
                "commit": COMMIT,
                "path": "packages/apps/Zed",
            },
            "Alpha": {
                "url": "https://github.com/owner/alpha.git",
                "commit": "b" * 40,
                "path": "external/alpha",
            },
            "Elsewhere": {
                "url": "https://gitlab.example.org/group/thing",
                "commit": "c" * 40,
                "path": "vendor/thing",
            },
        }

    def render(self, contract=None):
        return local_manifest.render(
            contract if contract is not None else self.contract
        )

    def test_one_remote_per_host_and_one_project_per_source(self):
        root = ElementTree.fromstring(self.render())
        remotes = {r.get("name"): r.get("fetch") for r in root.findall("remote")}
        self.assertEqual(
            remotes,
            {
                "github-com": "https://github.com/",
                "gitlab-example-org": "https://gitlab.example.org/",
            },
        )
        projects = [
            (p.get("name"), p.get("path"), p.get("revision"), p.get("remote"))
            for p in root.findall("project")
        ]
        self.assertEqual(
            projects,
            [
                ("owner/alpha", "external/alpha", "b" * 40, "github-com"),
                ("owner/zed", "packages/apps/Zed", COMMIT, "github-com"),
                ("group/thing", "vendor/thing", "c" * 40, "gitlab-example-org"),
            ],
        )

    def test_output_is_stable_whatever_the_contract_order(self):
        self.assertEqual(
            self.render(), self.render(dict(reversed(list(self.contract.items()))))
        )

    def test_a_project_without_a_path_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.render(
                {"Zed": {"url": "https://github.com/owner/zed", "commit": COMMIT}}
            )
        self.assertIn("needs a path for every project", str(caught.exception))

    def test_a_non_https_url_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.render(
                {
                    "Zed": {
                        "url": "http://github.com/owner/zed",
                        "commit": COMMIT,
                        "path": "a/Zed",
                    }
                }
            )
        self.assertIn("needs an https URL", str(caught.exception))

    def test_a_url_with_credentials_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            local_manifest.render(
                local_manifest.projects.load(
                    self.write(
                        {
                            "Zed": {
                                "url": "https://token@github.com/owner/zed",
                                "commit": COMMIT,
                                "path": "a/Zed",
                            }
                        }
                    )
                )
            )
        self.assertIn("carries credentials", str(caught.exception))

    def test_two_projects_on_one_path_are_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            local_manifest.projects.load(
                self.write(
                    {
                        "One": {
                            "url": "https://github.com/o/one",
                            "commit": COMMIT,
                            "path": "same/path",
                        },
                        "Two": {
                            "url": "https://github.com/o/two",
                            "commit": COMMIT,
                            "path": "same/path",
                        },
                    }
                )
            )
        self.assertIn("share the path", str(caught.exception))

    def write(self, sources):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        return path

    def run_tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = local_manifest.main(
                ["--contract", str(self.write(self.contract)), *args]
            )
        return code, out.getvalue(), err.getvalue()

    def test_check_passes_after_a_write_and_refuses_drift(self):
        output = self.tmp / "linux.xml"
        self.assertEqual(
            self.run_tool("--output", str(output)), (0, f"{output}: 3 project(s)\n", "")
        )
        self.assertEqual(self.run_tool("--output", str(output), "--check")[0], 0)
        self.contract["Zed"]["commit"] = "d" * 40
        code, _, err = self.run_tool("--output", str(output), "--check")
        self.assertEqual(code, 1)
        self.assertIn("does not match the contract", err)

    def test_source_writes_only_the_named_projects(self):
        output = self.tmp / "linux.xml"
        code, out, err = self.run_tool(
            "--output", str(output), "--source", "Zed", "--source", "Alpha"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("2 project(s)", out)
        root = ElementTree.fromstring(output.read_text(encoding="utf-8"))
        self.assertEqual(
            [p.get("path") for p in root.findall("project")],
            ["external/alpha", "packages/apps/Zed"],
        )

    def test_an_unknown_source_is_refused(self):
        code, _, err = self.run_tool(
            "--output", str(self.tmp / "x.xml"), "--source", "Nope"
        )
        self.assertEqual(code, 2)
        self.assertIn("no source named Nope", err)

    def test_check_refuses_a_missing_manifest(self):
        code, _, err = self.run_tool(
            "--output", str(self.tmp / "absent.xml"), "--check"
        )
        self.assertEqual(code, 1)
        self.assertIn("is missing", err)

    def test_the_committed_manifest_matches_the_contract(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = local_manifest.main(["--check"])
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertIn("matches the contract", out.getvalue())


if __name__ == "__main__":
    unittest.main()
