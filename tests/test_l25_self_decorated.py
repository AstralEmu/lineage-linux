# SPDX-License-Identifier: Apache-2.0
"""L25: the self-decorated windows patch is present, applies to the pins, bites.

Desktop windowing must not put its caption on a task whose app draws its own
title bar (PcWayland; the manifest property org.lineageos.desktop.
PROPERTY_SELF_DECORATED). The patch modules/linux/patches/frameworks/
0003-pcwayland-self-decorated-windows.patch carries that: DesktopModeCompat-
Policy reads the property (cached per component), DefaultWindowDecoration
gives freeform self-decorated tasks CaptionType.NO_CAPTION with their resize
edges kept, and the legacy decor path (DesktopModeWindowDecorViewModel when
the window-decoration-refactor flag is off) gives such tasks no decoration at
all. The unit side runs the committed pin fixtures: the live pins are the
affair of modules/linux/tests/l25/test.sh. No network here.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (
    ROOT
    / "modules/linux/patches/frameworks/0003-pcwayland-self-decorated-windows.patch"
)
CHECKER = ROOT / "modules/linux/tests/l25/check_l25.py"
FIXTURES = ROOT / "modules/linux/tests/l25/fixtures"
FRAMEWORKS = FIXTURES / "frameworks"
PCW = FIXTURES / "pcwayland"

PROPERTY_NAME = "org.lineageos.desktop.PROPERTY_SELF_DECORATED"
PROPERTY_MUTANT = "org.lineageos.desktop.PROPERTY_NOT_SELF_DECORATED"


TARGETS = [
    "core/java/com/android/internal/policy/DesktopModeCompatPolicy.java",
    "libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DefaultWindowDecoration.kt",
    "libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DesktopModeWindowDecorViewModel.java",
]


def run_git(args, cwd, check):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    return subprocess.run(
        ["git"] + args, cwd=cwd, env=env, capture_output=True, text=True, check=check
    )


class L25SelfDecorated(unittest.TestCase):
    def setUp(self):
        self.assertTrue(PATCH.is_file(), "the self-decorated windows patch is absent")
        self.work = Path(tempfile.mkdtemp(prefix="l25-unit-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def patched_repo(self):
        repo = self.work / "frameworks"
        for target in TARGETS:
            (repo / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FRAMEWORKS / target, repo / target)
        run_git(["init", "-q"], repo, check=True)
        run_git(["add", "-A"], repo, check=True)
        run_git(
            [
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@localhost",
                "commit",
                "-qm",
                "pin",
            ],
            repo,
            check=True,
        )
        run_git(["apply", str(PATCH)], repo, check=True)
        return repo

    def check(self, repo, expect_ok=True):
        proc = subprocess.run(
            ["python3", "-I", str(CHECKER), str(repo), str(PCW)],
            capture_output=True,
            text=True,
            check=False,
        )
        if expect_ok:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        else:
            self.assertNotEqual(proc.returncode, 0, "a mutated tree passed the checks")
        return proc

    def test_patch_applies_once_and_not_twice(self):
        repo = self.patched_repo()
        stale = run_git(["apply", "--check", str(PATCH)], repo, check=False)
        self.assertNotEqual(
            stale.returncode,
            0,
            "the patch applied a second time: it is not against the pin pre-image",
        )

    def test_checks_pass_on_the_patched_pins(self):
        proc = self.check(self.patched_repo())
        self.assertIn("ok P1", proc.stdout)

    def test_checks_bite(self):
        repo = self.patched_repo()
        policy = (repo / TARGETS[0]).read_text(encoding="utf-8")
        mutated = policy.replace(PROPERTY_NAME, PROPERTY_MUTANT, 1)
        self.assertNotEqual(
            policy, mutated, "the mutation did not change the checker target"
        )
        (repo / TARGETS[0]).write_text(mutated, encoding="utf-8")
        self.check(repo, expect_ok=False)
