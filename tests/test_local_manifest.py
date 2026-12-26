# SPDX-License-Identifier: Apache-2.0
"""The local manifest is generated from the contract, and CI refuses a stale one."""

import contextlib
import importlib.util
import io
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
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

    def test_a_host_without_a_name_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.render(
                {
                    "Zed": {
                        "url": "https://---/owner/zed",
                        "commit": COMMIT,
                        "path": "a/Zed",
                    }
                }
            )
        self.assertIn("no host to name a remote after", str(caught.exception))

    def test_two_hosts_that_normalise_to_one_remote_are_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.render(
                {
                    "One": {
                        "url": "https://GitHub.com/owner/one",
                        "commit": COMMIT,
                        "path": "a/One",
                    },
                    "Two": {
                        "url": "https://github.com/owner/two",
                        "commit": COMMIT,
                        "path": "a/Two",
                    },
                }
            )
        self.assertIn("two hosts want the same remote name", str(caught.exception))

    def test_a_url_without_an_owner_and_repository_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.render(
                {
                    "Zed": {
                        "url": "https://github.com/onlyrepo",
                        "commit": COMMIT,
                        "path": "a/Zed",
                    }
                }
            )
        self.assertIn("no owner/repository name", str(caught.exception))

    def test_the_cli_entry_point_runs_main(self):
        output = self.tmp / "cli.xml"
        argv = [
            "local_manifest.py",
            "--contract",
            str(self.write(self.contract)),
            "--output",
            str(output),
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(TOOLS / "local_manifest.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)
        self.assertTrue(output.is_file())


class ProjectsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, text):
        path = self.tmp / "contract.json"
        path.write_text(text, encoding="utf-8")
        return path

    def assert_load_fails(self, text, wanted):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            local_manifest.projects.load(self.write(text))
        self.assertIn(wanted, str(caught.exception))

    def test_safe_path_refuses_values_outside_the_tree(self):
        for value in (None, "", "a\\b", "/absolute", "..", "a/../b", "./a", "."):
            self.assertFalse(local_manifest.projects.safe_path(value), repr(value))
        self.assertTrue(local_manifest.projects.safe_path("packages/apps/Zed"))

    def test_an_unusable_contract_file_is_refused(self):
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            local_manifest.projects.load(self.tmp / "absent.json")
        self.assertIn("absent.json", str(caught.exception))
        self.assert_load_fails("{not json", "JSONDecodeError")
        self.assert_load_fails("{}", "'sources'")

    def test_sources_must_be_a_non_empty_object(self):
        self.assert_load_fails('{"sources": []}', "non-empty object")
        self.assert_load_fails('{"sources": {}}', "non-empty object")

    def test_each_source_is_validated(self):
        commit = "a" * 40
        self.assert_load_fails(
            json.dumps(
                {"sources": {"1bad": {"url": "https://h/o/r", "commit": commit}}}
            ),
            "is not [A-Za-z][A-Za-z0-9_.-]*",
        )
        self.assert_load_fails(
            json.dumps({"sources": {"Ok": "not-an-object"}}),
            "is not an object",
        )
        for url in ("", "-option", "https://host/a\nline", None):
            self.assert_load_fails(
                json.dumps({"sources": {"Ok": {"url": url, "commit": commit}}}),
                "url is missing or unusable",
            )
        self.assert_load_fails(
            json.dumps({"sources": {"Ok": {"url": "https://h/o/r", "commit": "XYZ"}}}),
            "commit is not a 40-digit lowercase sha1",
        )


class ReplacesTest(unittest.TestCase):
    """A source may name the base project it replaces on its tree path: the local
    manifest must remove that one first, or repo refuses the shared path."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.base = "LineageOS/android_packages_apps_Launcher3"
        self.fork = "mateusseiboth/android_packages_apps_Launcher3"
        self.commit = "a" * 40
        self.contract = {
            "Launcher3": {
                "url": f"https://github.com/{self.fork}",
                "commit": self.commit,
                "path": "packages/apps/Launcher3",
                "replaces": self.base,
            }
        }

    def write(self, sources):
        path = self.tmp / "contract.json"
        path.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        return path

    def load(self):
        return local_manifest.projects.load(self.write(self.contract))

    def test_the_replaced_base_is_removed_before_the_fork_takes_the_path(self):
        root = ElementTree.fromstring(local_manifest.render(self.contract))
        body = [(e.tag, e.get("name")) for e in root]
        self.assertEqual(
            body,
            [
                ("remote", "github-com"),
                ("remove-project", self.fork),
                ("remove-project", self.base),
                ("project", self.fork),
            ],
        )

    def test_replaces_is_carried_by_projects(self):
        self.assertEqual(self.load()["Launcher3"]["replaces"], self.base)

    def test_product_modules_is_carried_by_projects(self):
        self.contract["frameworks"] = {
            "url": "https://github.com/LineageOS/android_frameworks_base",
            "commit": COMMIT,
            "path": "frameworks/base",
            "product_modules": False,
        }
        self.assertFalse(self.load()["frameworks"]["product_modules"])

    def test_product_modules_must_be_a_boolean(self):
        self.contract["frameworks"] = {
            "url": "https://github.com/LineageOS/android_frameworks_base",
            "commit": COMMIT,
            "path": "frameworks/base",
            "product_modules": "false",
        }
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.load()
        self.assertIn("product_modules is not a boolean", str(caught.exception))

    def test_exclude_modules_is_carried_by_projects(self):
        self.contract["Launcher3"]["exclude_modules"] = ["Launcher3Go"]
        self.assertEqual(
            self.load()["Launcher3"].get("exclude_modules"), ["Launcher3Go"]
        )

    def test_exclude_modules_is_a_list_of_unique_module_names(self):
        for bad in ("Launcher3Go", ["1bad"], [3], ["A", "A"]):
            self.contract["Launcher3"]["exclude_modules"] = bad
            with self.assertRaises(local_manifest.projects.ProjectError) as caught:
                self.load()
            self.assertIn("exclude_modules", str(caught.exception))

    def test_replaces_needs_a_tree_path(self):
        del self.contract["Launcher3"]["path"]
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.load()
        self.assertIn("replaces needs a path", str(caught.exception))

    def test_replaces_is_a_project_name(self):
        self.contract["Launcher3"]["replaces"] = "1bad/"
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.load()
        self.assertIn("is not a project name", str(caught.exception))

    def test_replacing_itself_is_refused(self):
        self.contract["Launcher3"]["replaces"] = self.fork
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.load()
        self.assertIn("replaces itself", str(caught.exception))

    def test_two_sources_cannot_replace_the_same_base(self):
        other = dict(self.contract["Launcher3"], path="vendor/launcher2")
        with self.assertRaises(local_manifest.projects.ProjectError) as caught:
            self.load.__self__  # noqa: B018 - keeps the loader out of the locals
            local_manifest.projects.load(
                self.write({"Launcher3": self.contract["Launcher3"], "Twin": other})
            )
        self.assertIn("replace the same project", str(caught.exception))

    def test_render_leaves_a_source_without_replaces_unchanged(self):
        del self.contract["Launcher3"]["replaces"]
        root = ElementTree.fromstring(local_manifest.render(self.contract))
        self.assertEqual(
            [(e.tag, e.get("name")) for e in root],
            [
                ("remote", "github-com"),
                ("remove-project", self.fork),
                ("project", self.fork),
            ],
        )
