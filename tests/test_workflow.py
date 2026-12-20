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


class ShimTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.engine = base / "engine"
        self.engine.write_text(FAKE_ENGINE, encoding="utf-8")
        self.engine.chmod(0o755)
        self.log = base / "engine.log"
        self.env = {k: v for k, v in os.environ.items() if k != "CONTAINER_ENGINE"}
        self.env.update(
            REAL_CONTAINER_ENGINE=str(self.engine),
            FAKE_ENGINE_LOG=str(self.log),
            LINEAGE_REPO=str(ROOT),
            LINEAGE_SOURCES="PcWayland PcTerminal zstd",
        )

    def run_shim(self, *args, env=None, command=None):
        return subprocess.run(
            command or [str(SHIM), *args],
            env=self.env if env is None else env,
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self):
        if not self.log.exists():
            return []
        data = self.log.read_bytes().split(b"\0")
        calls, current = [], None
        for item in data:
            if item == b"BEGIN":
                current = []
            elif item == b"END":
                calls.append(current)
                current = None
            elif current is not None:
                current.append(item.decode("utf-8"))
        return calls

    def prepare(self, step="build"):
        return [
            "run",
            "--userns=keep-id",
            "--rm",
            "-v",
            "/src:/astraloid:ro",
            "astraloid-build",
            SCRIPT,
            "prepare",
            step,
        ]

    def test_version_passes_through(self):
        done = self.run_shim("--version")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "podman version 5.0.0")
        self.assertEqual(self.calls(), [["--version"]])

    def test_other_calls_pass_through(self):
        for args in (
            ["container", "inspect", "astraloid-build-x"],
            ["build", "-t", "astraloid-build", "-f", "x", "y"],
            ["run", "--rm", "astraloid-build", SCRIPT, "compile", "build"],
            ["run", "--rm", "astraloid-build", SCRIPT, "prepare", "sync"],
            [
                "run",
                "--rm",
                "astraloid-build",
                SCRIPT,
                "prepare",
                "module",
                "ThorAssistant",
            ],
            ["run", "--rm", "astraloid-build", SCRIPT, "check", "check"],
        ):
            done = self.run_shim(*args)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(self.calls()[-1], args)

    def test_prepare_build_runs_the_integration_after_the_overlay(self):
        done = self.run_shim(*self.prepare())
        self.assertEqual(done.returncode, 0, done.stderr)
        call = self.calls()[0]
        self.assertEqual(
            call[:5], ["run", "--userns=keep-id", "--rm", "-v", "/src:/astraloid:ro"]
        )
        self.assertEqual(call[5:7], ["-v", f"{ROOT}:/repo:ro"])
        self.assertEqual(call[7], "astraloid-build")
        self.assertEqual(call[8:10], ["bash", "-c"])
        self.assertEqual(
            call[10],
            "set -eo pipefail; /astraloid/scripts/in-container.sh prepare build && "
            "python3 /repo/tools/integrate.py apply /tree --source PcWayland "
            "--source PcTerminal --source zstd",
        )
        self.assertEqual(len(call), 11)

    def test_prepare_all_is_completed_too(self):
        done = self.run_shim(*self.prepare("all"))
        self.assertEqual(done.returncode, 0, done.stderr)
        command = self.calls()[0][-1]
        self.assertIn(f"{SCRIPT} prepare all && ", command)
        self.assertIn("tools/integrate.py apply /tree", command)

    def test_missing_repo_is_refused(self):
        env = dict(self.env, LINEAGE_REPO="")
        done = self.run_shim(*self.prepare(), env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("LINEAGE_REPO", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_repo_without_tools_is_refused(self):
        env = dict(self.env, LINEAGE_REPO=self.tmp.name)
        done = self.run_shim(*self.prepare(), env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not hold this repository", done.stderr)

    def test_missing_sources_is_refused(self):
        env = dict(self.env, LINEAGE_SOURCES="")
        done = self.run_shim(*self.prepare(), env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("LINEAGE_SOURCES", done.stderr)

    def test_bad_source_name_is_refused(self):
        env = dict(self.env, LINEAGE_SOURCES="PcWayland bad;name")
        done = self.run_shim(*self.prepare(), env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("bad source name", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_podman_is_detected_when_no_engine_is_named(self):
        bindir = Path(self.tmp.name) / "bin"
        bindir.mkdir()
        podman = bindir / "podman"
        podman.write_text(FAKE_ENGINE, encoding="utf-8")
        podman.chmod(0o755)
        env = dict(self.env, PATH=str(bindir))
        env.pop("REAL_CONTAINER_ENGINE")
        done = self.run_shim(
            "--version", env=env, command=["/bin/bash", str(SHIM), "--version"]
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls(), [["--version"]])

    def test_missing_engine_is_refused(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        env = dict(self.env, PATH=str(empty))
        env.pop("REAL_CONTAINER_ENGINE")
        done = self.run_shim(
            "--version", env=env, command=["/bin/bash", str(SHIM), "--version"]
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("podman or docker is required", done.stderr)


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.standalone = job_block(cls.text, "rom")
        cls.connected = job_block(cls.text, "rom-overlay")

    def test_inputs_select_the_mode(self):
        for want in (
            "      astraloid_ref:\n",
            "      astraloid_repository:\n",
            "        default: AstralEmu/Astraloid\n",
            "      astraloid_home:\n",
            "      astraloid_keys_dir:\n",
            "      signing:\n",
        ):
            self.assertIn(want, self.text)

    def test_standalone_is_the_default(self):
        self.assertIn("if: inputs.astraloid_ref == ''", self.standalone)
        self.assertIn("manifests/device.xml", self.standalone)
        self.assertIn("tools/integrate.py apply", self.standalone)
        self.assertNotIn("astraloid/astraloid", self.standalone)

    def test_connected_runs_only_with_an_astraloid_ref(self):
        self.assertIn("if: inputs.astraloid_ref != ''", self.connected)
        self.assertIn("repository: ${{ inputs.astraloid_repository }}", self.connected)
        self.assertIn("ref: ${{ inputs.astraloid_ref }}", self.connected)
        self.assertIn("path: astraloid", self.connected)
        self.assertIn("https://github.com/${SRC_REPO}.wiki.git", self.connected)
        self.assertIn("astraloid/astraloid sync", self.connected)
        self.assertIn("astraloid/astraloid build", self.connected)
        self.assertIn("astraloid/astraloid check", self.connected)
        self.assertIn("astraloid/astraloid stop", self.connected)

    def test_connected_never_adds_the_standalone_device_manifest(self):
        # astraloid.xml already declares the nine Thor device projects: a second
        # manifest with the same paths is a duplicate path for repo sync.
        self.assertNotIn("manifests/device.xml", self.connected)
        self.assertIn(
            '--output "$tree/.repo/local_manifests/linux.xml"', self.connected
        )

    def test_connected_order_sync_integrate_build_verify(self):
        steps = [
            "astraloid/astraloid sync",
            'CONTAINER_ENGINE="$GITHUB_WORKSPACE/tools/connected-engine.sh" astraloid/astraloid build',
            "tools/integrate.py verify",
            "astraloid/astraloid check",
            "tools/integrate.py check-output",
        ]
        positions = [self.connected.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions), steps)

    def test_connected_restores_earlier_patches_before_the_sync(self):
        sync = self.connected.index("astraloid/astraloid sync")
        restore = self.connected.index('tools/patchset.py restore --tree "$tree"')
        self.assertLess(restore, sync)

    def test_connected_build_step_hands_the_sources_to_the_engine_shim(self):
        # connected-engine.sh refuses an empty LINEAGE_SOURCES; the job holds the list
        # under LINUX_SOURCES, so a bare "export LINEAGE_SOURCES" exported nothing.
        self.assertIn("LINUX_SOURCES: PcWayland PcTerminal zstd", self.connected)
        self.assertIn('export LINEAGE_SOURCES="$LINUX_SOURCES"', self.connected)
        self.assertNotIn("export LINEAGE_SOURCES\n", self.connected)

    def test_connected_build_passes_the_read_only_job_token(self):
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", self.connected)
        self.assertIn("permissions:\n  contents: read\n", self.text)

    def test_connected_refuses_a_running_build_container(self):
        self.assertIn('container inspect "$name"', self.connected)
        self.assertIn("build_container_name", self.connected)
        self.assertIn("astraloid/astraloid stop", self.connected)

    def test_connected_collects_the_flashable_images_and_the_new_zip(self):
        # Only the five flashable images: every *.img of out/ is several GB
        # more (system, product, system_ext, ...) and made the upload slow.
        for job in (self.standalone, self.connected):
            self.assertIn("for image in boot dtbo vbmeta vendor_boot recovery; do", job)
            self.assertNotIn("*.img", job)
        self.assertIn('"$zip" -nt "$home/build-start"', self.connected)
        self.assertIn("name: rom", self.connected)
        self.assertIn("path: dist/", self.connected)

    def test_standalone_shares_the_astraloid_home(self):
        self.assertIn('home=$(dirname "$RUNNER_WORKSPACE")/astraloid', self.standalone)
        self.assertNotIn(
            'home=$(dirname "$RUNNER_WORKSPACE")/lineage-linux', self.standalone
        )
        self.assertIn(
            'tools/cleanup_home.py "$(dirname "$RUNNER_WORKSPACE")/lineage-linux" '
            '"$ASTRALOID_HOME"',
            self.standalone,
        )

    def test_standalone_refuses_a_build_container_of_the_shared_home(self):
        self.assertIn(
            "name=astraloid-build-$(printf '%s' \"$ASTRALOID_HOME\" | sha256sum | cut -c1-12)",
            self.standalone,
        )
        self.assertIn('container inspect "$name"', self.standalone)
        self.assertIn("./astraloid stop", self.standalone)

    def test_standalone_restores_the_shared_tree_to_pure_before_the_sync(self):
        guard = self.standalone.index(
            "Refuse a running build container of the Astraloid home"
        )
        pure = self.standalone.index('tools/pure_tree.py "$ASTRALOID_HOME/tree"')
        sync = self.standalone.index("name: Sync the LineageOS tree when missing")
        self.assertLess(guard, pure)
        self.assertLess(pure, sync)

    def test_header_documents_the_shared_home(self):
        head = self.text[: self.text.index("\non:\n")]
        self.assertIn("Both modes share the same", head)
        self.assertIn("tools/pure_tree.py", head)
        self.assertIn("tools/cleanup_home.py", head)

    def test_no_pull_request_and_no_persisted_credentials(self):
        trigger = self.text[
            self.text.index("\non:\n") : self.text.index("\npermissions:")
        ]
        self.assertNotIn("pull_request", trigger)
        checkouts = self.text.count("uses: actions/checkout@")
        credentials = self.text.count("persist-credentials: false")
        self.assertGreaterEqual(checkouts, 4)
        self.assertEqual(checkouts, credentials)

    def test_the_shim_is_executable_and_tagged(self):
        mode = SHIM.stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR)
        head = SHIM.read_text(encoding="utf-8").splitlines()[:2]
        self.assertEqual(
            head, ["#!/usr/bin/env bash", "# SPDX-License-Identifier: Apache-2.0"]
        )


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


class ShareTest(unittest.TestCase):
    """L23: the composite action, the reusable workflow and the README snippets."""

    @classmethod
    def setUpClass(cls):
        cls.action = ACTION.read_text(encoding="utf-8")
        cls.integrate = INTEGRATE.read_text(encoding="utf-8")
        cls.readme = README.read_text(encoding="utf-8")

    def test_action_is_a_composite_with_its_inputs(self):
        self.assertIn("runs:\n  using: composite\n", self.action)
        for name in (
            "tree",
            "module",
            "sources",
            "repository",
            "ref",
            "local_path",
            "engine",
            "image",
            "verify",
            "sync",
        ):
            self.assertIn(f"\n  {name}:\n", self.action)
        self.assertIn("\n  module:\n", self.action)
        self.assertIn("default: linux", self.action)
        self.assertIn("default: ''", self.action)
        self.assertIn("modules\n", self.action)
        self.assertIn("LINUX_ANDROID_MODULE", self.action)
        self.assertIn("tools/use_linux_android.py", self.action)
        self.assertIn("persist-credentials: false", self.action)
        self.assertIn("shell: bash", self.action)

    def test_action_keeps_the_callers_tree_and_device(self):
        self.assertNotIn("device.xml", self.action)
        self.assertNotIn("astraloid", self.action.lower())
        self.assertNotIn("lineage-linux-build", self.action)
        self.assertNotIn("local_manifests/device", self.action)

    def test_integrate_is_a_reusable_workflow(self):
        self.assertIn("on:\n  workflow_call:\n", self.integrate)
        self.assertIn("device:\n", self.integrate)
        self.assertIn("required: true", self.integrate)
        for name in (
            "branch",
            "variant",
            "module",
            "sources",
            "manifest_url",
            "tree",
            "build",
            "runs_on",
            "stack_repository",
            "stack_ref",
        ):
            self.assertIn(f"\n      {name}:\n", self.integrate)
        self.assertIn('--module "$LINUX_ANDROID_MODULE"', self.integrate)
        self.assertIn("permissions:\n  contents: read\n", self.integrate)
        self.assertNotIn("pull_request", self.integrate)
        self.assertIn("tools/use_linux_android.py", self.integrate)
        self.assertIn("if: inputs.build", self.integrate)
        self.assertIn('breakfast "$LINUX_ANDROID_DEVICE"', self.integrate)
        self.assertIn("persist-credentials: false", self.integrate)
        self.assertNotIn("device.xml", self.integrate)

    def test_readme_documents_both_ways(self):
        self.assertIn("## Use in your own LineageOS build", self.readme)
        self.assertIn("composite action", self.readme)
        self.assertIn("workflow_call", self.readme)
        blocks = yaml_blocks(self.readme)
        self.assertGreaterEqual(len(blocks), 2)
        action_block = blocks[0]
        self.assertIn(
            "uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow",
            action_block,
        )
        self.assertIn(
            "tree: ${{ github.workspace }}/lineage",
            action_block,
        )
        workflow_block = blocks[1]
        self.assertIn(
            "uses: AstralEmu/lineage-linux/.github/workflows/integrate.yml@flow",
            workflow_block,
        )
        self.assertIn("device: your_device", workflow_block)
        self.assertIn("build: true", workflow_block)

    def test_readme_input_table_matches_the_action(self):
        section = self.readme[
            self.readme.index("| Input |") : self.readme.index("### Full job")
        ]
        listed = set()
        for line in section.splitlines():
            if line.startswith("| `"):
                listed.add(line.split("`")[1])
        self.assertEqual(
            listed,
            {
                "tree",
                "module",
                "apps",
                "sources",
                "engine",
                "image",
                "sync",
                "verify",
                "local_path",
                "repository",
                "ref",
            },
        )
        for name in listed:
            self.assertIn(f"\n  {name}:\n", self.action)

    def test_readme_workflow_inputs_match_the_workflow(self):
        start = self.readme.index("Inputs: `device`")
        paragraph = self.readme[start : self.readme.index("\n\n", start)]
        for name in (
            "device",
            "branch",
            "variant",
            "module",
            "sources",
            "build",
            "runs_on",
        ):
            self.assertIn(f"`{name}`", paragraph)
            self.assertIn(f"\n      {name}:\n", self.integrate)

    def test_readme_documents_extension_modules(self):
        self.assertIn("## Extension modules", self.readme)
        for name in ("modules/<name>/", "modules/linux", "contract/interfaces.json"):
            self.assertIn(name, self.readme)
        self.assertIn("One step per module", self.readme)
        module_block = yaml_blocks(self.readme)[2]
        self.assertIn("module: linux", module_block)
        self.assertIn(
            "uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow",
            module_block,
        )
        self.assertIn("tools/local_manifest.py", self.readme)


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
