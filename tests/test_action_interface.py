# SPDX-License-Identifier: Apache-2.0
"""The shared surface of the composite action and the reusable workflow
(L31): the modules and manifest_only inputs exist, the repository fallback
holds github.action_repository only, and GITHUB_ENV receives the stack path
and the module list."""

import runpy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
ACTION = ROOT / ".github/actions/linux-android/action.yml"
INTEGRATE = ROOT / ".github/workflows/integrate.yml"


class ActionInterfaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = ACTION.read_text(encoding="utf-8")
        cls.integrate = INTEGRATE.read_text(encoding="utf-8")

    def test_inputs_modules_and_manifest_only_exist(self):
        for name in ("modules", "manifest_only"):
            self.assertIn(f"\n  {name}:", self.text)
        self.assertNotIn("\n  module:\n", self.text)

    def test_repository_fallback_is_the_action_repository_only(self):
        self.assertNotIn("AstralEmu/lineage-linux", self.text)
        self.assertIn(
            "repository: ${{ inputs.repository || github.action_repository }}",
            self.text,
        )

    def test_github_env_receives_the_stack_and_the_modules(self):
        for name in ("LINUX_ANDROID_STACK", "LINUX_ANDROID_MODULES"):
            self.assertIn(f'echo "{name}=', self.text)
        self.assertIn('>> "$GITHUB_ENV"', self.text)

    def apply_step(self, text, start_marker, end_marker):
        start = text.index(start_marker)
        return text[start : text.index(end_marker, start)]

    def test_the_tool_step_of_the_action_carries_no_caller_token(self):
        # The step the composite action delegates to runs the pinned apply and
        # verify of an arbitrary stack: the caller's token must not sit in its
        # env, only a repo sync consumes one (audit L61 4.3).
        block = self.apply_step(
            self.text,
            "name: Integrate the Linux Android stack into the tree",
            "name: Remove the tools checked out",
        )
        self.assertNotIn("GITHUB_TOKEN", block)

    def test_the_tool_step_of_the_workflow_carries_no_caller_token(self):
        block = self.apply_step(
            self.integrate,
            "name: Add the Linux Android stack to the tree",
            "name: Build the ROM",
        )
        self.assertNotIn("GITHUB_TOKEN", block)

    def test_the_tool_receives_the_new_flags_and_envs(self):
        self.assertIn('--modules "$LINUX_ANDROID_MODULES"', self.text)
        self.assertIn("args+=(--manifest-only)", self.text)
        self.assertIn("LINUX_ANDROID_MANIFEST_ONLY:", self.text)

    def test_integrate_renamed_module_to_modules(self):
        self.assertIn("\n      modules:\n", self.integrate)
        self.assertNotIn("\n      module:\n", self.integrate)
        self.assertIn("LINUX_ANDROID_MODULES: ${{ inputs.modules }}", self.integrate)
        self.assertIn('--modules "$LINUX_ANDROID_MODULES"', self.integrate)
        self.assertNotIn("LINUX_ANDROID_MODULE:", self.integrate)


class EntryPointTest(unittest.TestCase):
    def test_entry_point_runs_the_main_guard(self):
        with (
            mock.patch.object(unittest, "main") as main,
            mock.patch.object(sys, "argv", ["test_action_interface.py"]),
        ):
            runpy.run_path(__file__, run_name="__main__")
        main.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
