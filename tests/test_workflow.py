# SPDX-License-Identifier: Apache-2.0
"""The two modes of the ROM workflow and the container engine shim of the
connected mode: pure LineageOS standalone, or the Astraloid overlay with this
repository's Linux stack applied inside Astraloid's keyless prepare container."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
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
        paths = sorted(
            p
            for name in SCAN_DIRS
            for p in (ROOT / name).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        matches = [
            f"{path.relative_to(ROOT)}:{number}"
            for path in paths
            for number, line in enumerate(
                path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
            )
            if "astraloid" in line.lower()
        ]
        self.assertEqual(matches, [])

    def test_readme_exempt_lines_are_the_only_ones_left(self):
        matches = [
            line
            for line in README_PATH.read_text(encoding="utf-8").splitlines()
            if "astraloid" in line.lower()
        ]
        self.assertEqual(sorted(matches), sorted(README_EXEMPT))


class ImageWorkflowTest(unittest.TestCase):
    """L37: the image workflow publishes the release the ROM supply resolves."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/image.yml").read_text(encoding="utf-8")

    def test_it_assembles_and_publishes_the_image(self):
        self.assertIn("workflow_dispatch:", self.text)
        self.assertIn("schedule:", self.text)
        self.assertIn('paths: ["image/**"', self.text)
        self.assertIn("bash image/build-image.sh", self.text)
        self.assertIn("gh release create pc-image", self.text)
        self.assertIn("gh release upload pc-image", self.text)

    def test_the_body_line_carries_the_digest_the_supply_reads(self):
        self.assertIn("pc-image.zip: sha256:", self.text)
        note = (ROOT / "tools/pc_image.py").read_text(encoding="utf-8")
        self.assertIn('ZIP_NOTE = "pc-image.zip: sha256:"', note)

    def test_the_publication_state_is_recorded_on_the_workflow(self):
        """The trigger facts a ROM-build debugger needs are in the file itself."""
        self.assertIn("until this workflow has run at least once", self.text)
        self.assertIn("token push starts no workflow", self.text)
        self.assertIn("until then the roll comes from pushes", self.text)

    def test_no_secret_and_no_prerelease_publishing(self):
        self.assertNotIn("pull_request", self.text)
        self.assertIn("contents: write", self.text)
        self.assertNotIn("prerelease", self.text)


class CiDockerPinTest(unittest.TestCase):
    """Audit L61 4.5: the docker images of ci.yml compile the SELinux
    policies, so a moving tag would compile against the apt state of the
    day; every image is pinned by digest."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    def images(self):
        return [
            token
            for line in self.text.splitlines()
            if not line.lstrip().startswith("#")
            for token in re.findall(r"docker\.io/library/\S+", line)
        ]

    def test_the_images_are_pinned_by_digest(self):
        images = self.images()
        self.assertTrue(images)
        for image in images:
            self.assertRegex(
                image,
                r"^docker\.io/library/[\w.//-]+:[\w.-]+@sha256:[0-9a-f]{64}$",
            )

    def test_the_moving_tag_cannot_be_resolved_loose(self):
        self.assertNotIn("ubuntu:rolling bash", self.text)


class BrandingOptionsTest(unittest.TestCase):
    """The asset options of the branding module reach every layer of the run."""

    def reads(self, relative):
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_the_branding_options_reach_the_tools(self):
        action = self.reads(".github/actions/linux-android/action.yml")
        integrate = self.reads(".github/workflows/integrate.yml")
        readme = self.reads("README.md")
        for name in (
            "bootanimation",
            "recovery-images",
            "recovery-colors",
            "diagnostics",
        ):
            self.assertIn("\n  " + name + ":\n", action)
            self.assertIn("\n      " + name + ":\n", integrate)
            self.assertIn("`" + name + "`", readme)
        for env in ("BOOTANIMATION", "RECOVERY_IMAGES", "RECOVERY_COLORS"):
            self.assertIn("LINUX_ANDROID_" + env, action)
            self.assertIn("LINUX_ANDROID_" + env, integrate)
        for option, env in (
            ("--bootanimation", "BOOTANIMATION"),
            ("--recovery-images", "RECOVERY_IMAGES"),
            ("--recovery-colors", "RECOVERY_COLORS"),
            ("--diagnostics", "DIAGNOSTICS"),
        ):
            self.assertIn(option + ' "$LINUX_ANDROID_' + env + '"', integrate)
        self.assertIn("An asset module (empty `sources`)", readme)
