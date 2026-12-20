# SPDX-License-Identifier: Apache-2.0
"""The two modes of the ROM workflow and the container engine shim of the
connected mode: pure LineageOS standalone, or the Astraloid overlay with this
repository's Linux stack applied inside Astraloid's keyless prepare container."""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/build.yml"
SHIM = ROOT / "tools/connected-engine.sh"
SCRIPT = "/astraloid/scripts/in-container.sh"

FAKE_ENGINE = """#!/bin/bash
{
    printf 'BEGIN\\0'
    printf '%s\\0' "$@"
    printf 'END\\0'
} >> "$FAKE_ENGINE_LOG"
if [ "${1:-}" = --version ]; then
    printf 'podman version 5.0.0\\n'
fi
exit 0
"""


def job_block(text, name):
    """The lines of one job of the workflow, from its header to the next job."""
    lines = text.splitlines(keepends=True)
    header = f"  {name}:\n"
    start = next(i for i, line in enumerate(lines) if line == header)
    out = []
    for line in lines[start:]:
        if out and line.startswith("  ") and not line.startswith("   "):
            break
        out.append(line)
    return "".join(out)






ACTION = ROOT / ".github/actions/linux-android/action.yml"
INTEGRATE = ROOT / ".github/workflows/integrate.yml"
README = ROOT / "README.md"


def yaml_blocks(text):
    """The fenced yaml code blocks of a markdown file."""
    blocks, current = [], None
    for line in text.splitlines():
        if current is None and line.strip() == "```yaml":
            current = []
        elif current is not None and line.strip() == "```":
            blocks.append("\n".join(current))
            current = None
        elif current is not None:
            current.append(line)
    return blocks




BUILDTREE = ROOT / ".github/workflows/build.yml"
SCAN_DIRS = (".github", "tools", "modules", "contract")
README_PATH = ROOT / "README.md"
README_EXEMPT = {
    "fragment. It does not add any device manifest and does not need the Astraloid",
}


class NewWorkflowTest(unittest.TestCase):
    """L31: one one-shot dispatch build; no Astraloid pipeline remains."""

    @classmethod
    def setUpClass(cls):
        cls.text = BUILDTREE.read_text(encoding="utf-8")

    def test_one_dispatch_build_without_a_second_rom_job(self):
        trigger = self.text[
            self.text.index("\non:\n") : self.text.index("\npermissions:")
        ]
        self.assertIn("workflow_dispatch:", trigger)
        self.assertNotIn("pull_request", trigger)
        self.assertNotIn("schedule", trigger)
        self.assertNotIn("rom-overlay", self.text)
        self.assertNotIn("astraloid_ref", self.text)
        self.assertIn("\n  test:\n", self.text)
        self.assertIn("\n  rom:\n", self.text)

    def test_caller_inputs_drive_the_build(self):
        for name in ("manifest_url", "device_manifest", "modules"):
            self.assertIn(f"\n      {name}:\n", self.text)
        self.assertIn("https://github.com/LineageOS/android.git", self.text)
        self.assertIn("manifests/device.xml", self.text)

    def test_the_home_and_the_image_are_caller_variables(self):
        self.assertIn("vars.LINUX_ANDROID_HOME", self.text)
        self.assertIn("vars.LINUX_ANDROID_BUILD_IMAGE", self.text)
        self.assertNotIn("localhost/astraloid-build", self.text)
        self.assertNotIn("ASTRALOID_", self.text)

    def test_the_module_ticks_drive_the_integration(self):
        self.assertIn('names == ["none"]', self.text)
        self.assertIn('--modules "$LINUX_ANDROID_MODULES"', self.text)
        self.assertIn("tools/use_linux_android.py", self.text)
        self.assertIn("repo sync", self.text)
        self.assertIn("m bacon", self.text)


class NegativeScanTest(unittest.TestCase):
    """L31: no astraloid literal remains in the pipeline directories.

    The only exempt file is the repository README, whose single prose line
    above names the sibling ROM project; the exact exempt lines are listed
    here, every other line of every other file must match zero times.
    """

    def test_no_astraloid_literal_under_the_pipeline_dirs(self):
        matches = []
        for name in SCAN_DIRS:
            for path in sorted((ROOT / name).rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                for number, line in enumerate(text.splitlines(), 1):
                    if "astraloid" in line.lower():
                        matches.append(f"{path.relative_to(ROOT)}:{number}")
        self.assertEqual(matches, [])

    def test_readme_exempt_lines_are_the_only_ones_left(self):
        matches = [
            line
            for line in README_PATH.read_text(encoding="utf-8").splitlines()
            if "astraloid" in line.lower()
        ]
        self.assertEqual(sorted(matches), sorted(README_EXEMPT))