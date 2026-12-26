# SPDX-License-Identifier: Apache-2.0
"""Every extension module README carries the standard workflow snippet (owner
order 2026-12-22): a uses: linux-android step whose inputs are declared in the
composite action, whose modules value names only modules of the contract, and
whose module_options keys are among the options the contract declares."""

import json
import re
import runpy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ACTION = ROOT / ".github/actions/linux-android/action.yml"
CONTRACT = ROOT / "contract/interfaces.json"
USES = "uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow"
YAML_BLOCK = re.compile(r"^```yaml\n(.*?)^```", re.MULTILINE | re.DOTALL)
INPUT_LINE = re.compile(r"^ {10}([a-z][a-z0-9_]*):[ ]?(.*)$")
OPTION_TOKEN = re.compile(r"([A-Za-z][a-zA-Z0-9_]*)=")


def unquoted(text):
    """The words of a YAML scalar, its quotes dropped."""
    return text.replace(chr(39), "").replace(chr(34), "").split()


def action_inputs(text):
    """The names of the top-level inputs the action declares."""
    body = text.split("\ninputs:\n", 1)[1].split("\nruns:\n", 1)[0]
    return frozenset(re.findall(r"^ {2}([a-z][a-z0-9_]*):\s*$", body, re.MULTILINE))


def contract_modules(text):
    """Every module name of the contract and the keys of its options."""
    data = json.loads(text)
    return {m["name"]: sorted(m.get("options", {})) for m in data["modules"]}


def step_entries(snippet):
    """The (key, value) pairs under the first uses: line of the snippet."""
    entries = []
    started = False
    for line in snippet.splitlines():
        if not started:
            started = USES in line
            continue
        match = INPUT_LINE.match(line)
        if match:
            entries.append((match.group(1), match.group(2)))
    return entries


def readme_failures(name, readme, inputs, modules):
    """Why the README of one module misses the standard snippet."""
    if not any(USES in block for block in YAML_BLOCK.findall(readme)):
        return [f"{name}: no ```yaml block carries a uses: linux-android step"]
    problems = []
    for block in YAML_BLOCK.findall(readme):
        if USES not in block:
            continue
        present = {}
        for key, value in step_entries(block):
            present.setdefault(key, []).append(value)
        unknown = sorted(set(present) - set(inputs))
        if unknown:
            problems.append(
                f"{name}: input(s) {unknown} not declared in the action inputs"
            )
        picks = unquoted(" ".join(present.get("modules", [])))
        if not picks:
            problems.append(f"{name}: the step carries no modules: value")
        wanted = []
        for pick in picks:
            options = modules.get(pick)
            if options is None:
                problems.append(
                    f"{name}: modules: names {pick}, absent from the contract"
                )
                continue
            if pick != name:
                problems.append(f"{name}: the step installs {pick}, not {name}")
            wanted += options
        for value in present.get("module_options", []):
            for option in OPTION_TOKEN.findall(value):
                if option not in wanted:
                    problems.append(
                        f"{name}: module_options carries {option}, not an "
                        "option declared for it in the contract"
                    )
    return problems


FIXTURE_INPUTS = frozenset(("tree", "modules", "module_options", "apps"))
FIXTURE_MODULES = {"dock": [], "apps": ["abi"]}


def fixture_step(*with_lines):
    """A README snippet built from with: lines, for the checker fixtures."""
    body = "".join(f"          {line}\n" for line in with_lines)
    header = f"```yaml\n      - name: Step\n        {USES}\n        with:\n"
    return f"{header}{body}```\n"


class SnippetChecksTest(unittest.TestCase):
    """Each refusal of the checker, on a fixture snippet."""

    def check(self, readme, module="dock"):
        return readme_failures(module, readme, FIXTURE_INPUTS, FIXTURE_MODULES)

    def test_a_correct_step_passes(self):
        self.assertEqual(self.check(fixture_step("modules: dock")), [])

    def test_a_file_without_uses_block_fails(self):
        problems = self.check("```yaml\n      - name: X\n```\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("uses: linux-android", problems[0])

    def test_a_yaml_block_without_uses_is_ignored(self):
        readme = "```yaml\n      - name: X\n```\n"
        self.assertEqual(self.check(readme + fixture_step("modules: dock")), [])

    def test_the_singular_module_input_fails(self):
        problems = self.check(fixture_step("module: dock"))
        self.assertIn("not declared in the action inputs", "\n".join(problems))

    def test_a_module_absent_from_the_contract_fails(self):
        problems = self.check(fixture_step("modules: nosuch"))
        self.assertEqual(len(problems), 1)
        self.assertIn("absent from the contract", problems[0])

    def test_a_snippet_of_another_module_fails(self):
        problems = self.check(fixture_step("modules: apps"))
        self.assertEqual(len(problems), 1)
        self.assertIn("installs apps, not dock", problems[0])

    def test_a_step_without_a_modules_value_fails(self):
        problems = self.check(fixture_step())
        self.assertEqual(len(problems), 1)
        self.assertIn("carries no modules: value", problems[0])

    def test_an_option_the_contract_does_not_declare_fails(self):
        readme = fixture_step("modules: dock", "module_options: color=red")
        problems = self.check(readme)
        self.assertEqual(len(problems), 1)
        self.assertIn("not an option declared", problems[0])

    def test_the_declared_option_of_the_module_passes(self):
        readme = fixture_step("modules: apps", "module_options: abi=auto")
        self.assertEqual(self.check(readme, module="apps"), [])


class ModuleReadmesTest(unittest.TestCase):
    """The README of every declared module carries a correct snippet."""

    @classmethod
    def setUpClass(cls):
        cls.inputs = action_inputs(ACTION.read_text(encoding="utf-8"))
        cls.modules = contract_modules(CONTRACT.read_text(encoding="utf-8"))

    def test_the_action_declares_the_snippet_inputs(self):
        for name in ("tree", "modules", "module_options"):
            self.assertIn(name, self.inputs)

    def test_the_contract_and_the_module_directories_agree(self):
        dirs = sorted(p.name for p in (ROOT / "modules").iterdir() if p.is_dir())
        self.assertEqual(sorted(self.modules), dirs)

    def test_every_declared_module_readme_carries_the_snippet(self):
        for name in sorted(self.modules):
            readme = ROOT / "modules" / name / "README.md"
            self.assertTrue(
                readme.is_file(), f"{name}: no README.md declaring the module"
            )
            problems = readme_failures(
                name,
                readme.read_text(encoding="utf-8"),
                self.inputs,
                self.modules,
            )
            self.assertEqual(problems, [], f"{name}: {problems}")


class EntryPointTest(unittest.TestCase):
    def test_entry_point_runs_the_main_guard(self):
        with (
            mock.patch.object(unittest, "main") as main,
            mock.patch.object(sys, "argv", ["test_module_readme_workflow.py"]),
        ):
            runpy.run_path(__file__, run_name="__main__")
        main.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
