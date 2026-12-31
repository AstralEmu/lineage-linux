# SPDX-License-Identifier: Apache-2.0
"""use_linux_android.py integrates the stack into a plain LineageOS tree the
caller synced: it adds only linux.xml beside the caller's manifests, restores
earlier patches, applies and verifies, on the host or through a container."""

import contextlib
import importlib.util
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
SPEC = importlib.util.spec_from_file_location(
    "use_linux_android", ROOT / "tools/use_linux_android.py"
)
assert SPEC is not None and SPEC.loader is not None
use_linux_android = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(use_linux_android)

APP_BP = """android_app {
    name: "App",
    system_ext_specific: true,
    privileged: true,
}
"""

CONTAINERD_BP = """cc_binary {
    name: "daemon",
    system_ext_specific: true,
    init_rc: ["daemon.rc"],
}
"""

CALLER_MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project name="LineageOS/android_device_vendor_board" path="device/vendor/board" revision="lineage-24.0" />
</manifest>
"""


def git(*args, cwd):
    done = subprocess.run(
        ["git", *args], check=False, cwd=str(cwd), capture_output=True, text=True
    )
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


# A minimal valid policy patch for the module that carries platform patches;
# the fake engine only logs the command, never applies it.
POLICY_PATCH = [
    "diff --git a/private/p.te b/private/p.te",
    "new file mode 100644",
    "--- /dev/null",
    "+++ b/private/p.te",
    "@@ -0,0 +1 @@",
    "+policy",
]


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.tree = self.tmp / "lineage"
        (self.tree / ".repo/local_manifests").mkdir(parents=True)
        self.caller_manifest = self.tree / ".repo/local_manifests/caller.xml"
        self.caller_manifest.write_text(CALLER_MANIFEST, encoding="utf-8")
        self.other = self.tree / "keep.txt"
        self.other.write_text("untouched\n", encoding="utf-8")
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/aosp_board.mk\n", encoding="utf-8"
        )
        (device / "aosp_board.mk").write_text(
            "PRODUCT_NAME := aosp_board\n", encoding="utf-8"
        )
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        app = self.source("apps/App", APP_BP, {"README.md": "app\n"})
        daemon = self.source("apps/Daemon", CONTAINERD_BP, {"README.md": "daemon\n"})
        (self.tree / "apps/Daemon/sepolicy/private").mkdir(parents=True)
        (self.tree / "apps/Daemon/sepolicy/private/file_contexts").write_text(
            "x\n", encoding="utf-8"
        )
        self.stack = self.tmp / "stack"
        shutil.copytree(ROOT / "tools", self.stack / "tools")
        (self.stack / "contract").mkdir()
        self.contract = {
            "App": {
                "url": "https://example.invalid/owner/app",
                "commit": app,
                "path": "apps/App",
            },
            "Daemon": {
                "url": "https://example.invalid/owner/daemon",
                "commit": daemon,
                "path": "apps/Daemon",
            },
        }
        (self.stack / "contract/interfaces.json").write_text(
            json.dumps({"sources": self.contract}), encoding="utf-8"
        )
        patch = self.stack / "patches/App/0001-app-readme.patch"
        patch.parent.mkdir(parents=True)
        readme = self.tree / "apps/App/README.md"
        readme.write_text("app\npatched\n", encoding="utf-8")
        git(
            "diff",
            f"--output={patch}",
            "--",
            "README.md",
            cwd=self.tree / "apps/App",
        )
        git("checkout", "--", "README.md", cwd=self.tree / "apps/App")

    def source(self, path, bp, files):
        dest = self.tree / path
        dest.mkdir(parents=True)
        (dest / "Android.bp").write_text(bp, encoding="utf-8")
        for name, text in files.items():
            (dest / name).write_text(text, encoding="utf-8")
        git("init", "-q", ".", cwd=dest)
        git("add", "-A", cwd=dest)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
            cwd=dest,
        )
        return git("rev-parse", "HEAD", cwd=dest)

    def fake_repo(self, directory, log):
        bindir = self.tmp / directory
        bindir.mkdir()
        repo = bindir / "repo"
        repo.write_text(
            "#!/bin/sh\n"
            f"{{ printf 'cwd=%s' \"$PWD\"; printf ' %s' \"$@\"; printf '\\n'; }} >> {log}\n",
            encoding="utf-8",
        )
        repo.chmod(0o755)
        return str(bindir) + os.pathsep + os.environ["PATH"]


class HelperTest(unittest.TestCase):
    def test_source_names(self):
        self.assertEqual(
            use_linux_android.source_names("PcWayland  PcTerminal"),
            ["PcWayland", "PcTerminal"],
        )
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.source_names("   ")
        self.assertIn("empty", str(raised.exception))
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.source_names("ok bad;name -x")
        self.assertIn("bad;name, -x", str(raised.exception))

    def test_git_failure_is_an_assertion(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with self.assertRaises(AssertionError):
            git("rev-parse", "--no-such-option", cwd=Path(tmp.name))

    def test_contract_paths(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name)
        (stack / "contract").mkdir()
        contract = stack / "contract/interfaces.json"
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.contract_paths(stack, ["App"])
        self.assertIn("interfaces.json", str(raised.exception))
        contract.write_text("{", encoding="utf-8")
        with self.assertRaises(use_linux_android.StackError):
            use_linux_android.contract_paths(stack, ["App"])
        contract.write_text(
            '{"sources": {"App": {"path": "apps/App"}, "NoPath": {}}}', encoding="utf-8"
        )
        self.assertEqual(use_linux_android.contract_paths(stack, ["App"]), ["apps/App"])
        for name in ("Missing", "NoPath"):
            with self.assertRaises(use_linux_android.StackError) as raised:
                use_linux_android.contract_paths(stack, [name])
            self.assertIn("no source named", str(raised.exception))

    def test_selection_refuses_an_invalid_module_declaration(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name)
        (stack / "contract").mkdir()
        contract = stack / "contract/interfaces.json"
        contract.write_text('{"sources": {}, "modules": []}', encoding="utf-8")
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.selection(stack, "linux", "")
        self.assertIn("non-empty list", str(raised.exception))

    def test_stack_dir_validation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name)
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.stack_dir(stack)
        self.assertIn("tools/integrate.py is missing", str(raised.exception))

    def test_translate_maps_tree_and_stack_only(self):
        runner = use_linux_android.Runner(
            "podman", "img", Path("/tmp/t"), Path("/tmp/s")
        )
        self.assertEqual(runner.translate("/tmp/t"), "/tree")
        self.assertEqual(runner.translate("/tmp/t/a/b"), "/tree/a/b")
        self.assertEqual(runner.translate("/tmp/s"), "/stack")
        self.assertEqual(runner.translate("/tmp/s/tools/x.py"), "/stack/tools/x.py")
        self.assertEqual(runner.translate("/usr/bin/python3"), "/usr/bin/python3")
        self.assertEqual(runner.translate("/tmp/tt"), "/tmp/tt")

    def test_command_podman_and_docker(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        tree, stack = base / "t", base / "s"
        tree.mkdir()
        stack.mkdir()
        podman = use_linux_android.Runner("podman", "img", tree, stack)
        argv, cwd = podman.command(["python3", str(stack / "tools/x.py")], cwd=tree)
        self.assertIsNone(cwd)
        self.assertEqual(argv[:3], ["podman", "run", "--rm"])
        self.assertIn("--userns=keep-id", argv)
        self.assertIn(f"{tree.resolve()}:/tree", argv)
        self.assertIn(f"{stack.resolve()}:/stack:ro", argv)
        self.assertEqual(argv[-3:], ["img", "python3", "/stack/tools/x.py"])
        self.assertIn("/tree", argv)
        docker = use_linux_android.Runner("docker", "img", tree, stack)
        argv, _ = docker.command(["true"])
        self.assertIn("--user", argv)
        self.assertIn(f"{os.getuid()}:{os.getgid()}", argv)
        self.assertEqual(argv[-2:], ["img", "true"])

    def test_command_needs_repo_for_the_sync(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        tree, stack = base / "t", base / "s"
        tree.mkdir()
        stack.mkdir()
        runner = use_linux_android.Runner("podman", "img", tree, stack)
        with (
            mock.patch.object(shutil, "which", return_value=None),
            self.assertRaises(use_linux_android.StackError) as raised,
        ):
            runner.command(["repo", "sync"], cwd=tree, needs_repo=True)
        self.assertIn("needs repo on the host", str(raised.exception))
        with mock.patch.object(shutil, "which", return_value="/usr/bin/repo"):
            argv, _ = runner.command(["repo", "sync"], cwd=tree, needs_repo=True)
        self.assertIn("/usr/bin/repo:/usr/local/bin/repo:ro", argv)

    def test_run_failure_and_missing_engine(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        runner = use_linux_android.Runner("podman", "img", base, base)
        with (
            mock.patch.object(subprocess, "run", side_effect=OSError("no engine")),
            self.assertRaises(use_linux_android.StackError) as raised,
        ):
            runner.run(["true"])
        self.assertIn("podman: no engine", str(raised.exception))
        with (
            mock.patch.object(
                subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 3, "", ""),
            ),
            self.assertRaises(use_linux_android.StackError) as raised,
        ):
            runner.run(["podman", "run"])
        self.assertIn("exit 3", str(raised.exception))


class IntegrateTest(Fixture):
    def run_tool(self, **kwargs):
        out = io.StringIO()
        sources = kwargs.pop("sources", "App Daemon")
        options = {"engine": "host", "sync": False, "out": out.write}
        options.update(kwargs)
        use_linux_android.run(self.tree, self.stack, sources, **options)
        return out.getvalue()

    def test_plain_tree_gets_only_linux_manifest_and_keeps_caller_files(self):
        self.assertFalse((self.tree / ".repo/local_manifests/device.xml").exists())
        out = self.run_tool()
        manifests = sorted(
            p.name for p in (self.tree / ".repo/local_manifests").iterdir()
        )
        self.assertEqual(manifests, ["caller.xml", "linux.xml"])
        self.assertEqual(
            self.caller_manifest.read_text(encoding="utf-8"), CALLER_MANIFEST
        )
        self.assertEqual(self.other.read_text(encoding="utf-8"), "untouched\n")
        self.assertIn("use_linux_android:", out)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("written by tools/integrate.py", board)
        product = (self.tree / "vendor/extra/linux/product.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("PRODUCT_PACKAGES += ", product)
        # The App patch of the stack is applied by integrate.py apply.
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "app\npatched\n",
        )

    def test_earlier_patches_are_restored_before_apply(self):
        git(
            "apply",
            str(self.stack / "patches/App/0001-app-readme.patch"),
            cwd=self.tree / "apps/App",
        )
        self.run_tool()
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "app\npatched\n",
        )

    def test_sync_runs_only_the_selected_projects(self):
        log = self.tmp / "repo.log"
        path = self.fake_repo("bin", log)
        with mock.patch.dict(os.environ, {"PATH": path}):
            self.run_tool(sync=True)
        line = log.read_text(encoding="utf-8").strip()
        self.assertTrue(line.startswith(f"cwd={self.tree.resolve()} sync "), line)
        self.assertIn("--force-sync", line)
        self.assertTrue(line.endswith(" apps/App apps/Daemon"), line)
        self.assertEqual(
            sorted(p.name for p in (self.tree / ".repo/local_manifests").iterdir()),
            ["caller.xml", "linux.xml"],
        )

    def test_a_source_without_a_patch_set_skips_the_restore(self):
        contract_file = self.stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        contract["sources"]["NoPatch"] = {
            "url": "https://example.invalid/owner/app",
            "commit": "0" * 40,
            "path": "apps/App",
        }
        contract_file.write_text(json.dumps(contract), encoding="utf-8")
        log = self.tmp / "nopatch.log"
        bindir = self.tmp / "bin-nopatch"
        bindir.mkdir()
        # The source has no patch set: no per-source restore call, and the whole caller list is asserted below.
        engine = bindir / "podman"
        engine.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {log}\nexit 0\n",
            encoding="utf-8",
        )
        engine.chmod(0o755)
        with mock.patch.dict(
            os.environ, {"PATH": str(bindir) + os.pathsep + os.environ["PATH"]}
        ):
            use_linux_android.run(
                self.tree,
                self.stack,
                "NoPatch",
                engine="podman",
                sync=False,
                verify=False,
                out=lambda _l: None,
            )
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 4, lines)
        self.assertIn("/stack/tools/platform_patches.py restore /tree", lines[0])
        self.assertIn("/stack/tools/local_manifest.py", lines[1])
        self.assertIn(
            "/stack/tools/apps_module.py sepolicy-restore --tree /tree", lines[2]
        )
        self.assertIn(
            "/stack/tools/integrate.py apply /tree --source NoPatch", lines[3]
        )

    def test_unknown_sources_and_bad_engine_are_refused(self):
        with self.assertRaises(use_linux_android.StackError) as raised:
            self.run_tool(sources="NoSuch")
        self.assertIn("no source named NoSuch", str(raised.exception))
        with self.assertRaises(use_linux_android.StackError) as raised:
            self.run_tool(engine="lxc")
        self.assertIn("engine must be one of", str(raised.exception))

    def test_a_tree_without_repo_is_refused(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.run(
                plain, self.stack, "App", sync=False, verify=False, out=lambda _l: None
            )
        self.assertIn("not a synced LineageOS tree", str(raised.exception))

    def test_container_engine_receives_translated_calls(self):
        log = self.tmp / "engine.log"
        bindir = self.tmp / "bin-engine"
        bindir.mkdir()
        engine = bindir / "podman"
        engine.write_text(
            "#!/bin/sh\n"
            f"{{ printf '%s' \"$PWD\"; for a in \"$@\"; do printf ' %s' \"$a\"; done; printf '\\n'; }} >> {log}\n"
            'case " $* " in *verify*) exit 4 ;; esac\n',
            encoding="utf-8",
        )
        engine.chmod(0o755)
        env = {"PATH": str(bindir) + os.pathsep + os.environ["PATH"]}
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(use_linux_android.StackError) as raised:
                use_linux_android.run(
                    self.tree,
                    self.stack,
                    "App Daemon",
                    engine="podman",
                    image="myimage",
                    sync=False,
                    out=lambda _l: None,
                )
            self.assertIn("exit 4", str(raised.exception))
            calls = log.read_text(encoding="utf-8").splitlines()
            joined = "\n".join(calls)
            self.assertEqual(len(calls), 6, joined)
            self.assertIn("myimage", calls[0])
            self.assertIn(f"{self.tree.resolve()}:/tree", calls[0])
            self.assertIn("/stack/tools/platform_patches.py restore /tree", calls[0])
            self.assertIn(
                "/stack/tools/patchset.py restore --tree /tree --any-revision --source App",
                calls[1],
            )
            self.assertIn("/stack/tools/local_manifest.py", calls[2])
            self.assertIn(
                "/stack/tools/apps_module.py sepolicy-restore --tree /tree", calls[3]
            )
            self.assertIn(
                "/stack/tools/integrate.py apply /tree --source App --source Daemon",
                calls[4],
            )
            self.assertIn(
                "/stack/tools/integrate.py verify /tree --source App --source Daemon",
                calls[5],
            )
            log.write_text("", encoding="utf-8")
            use_linux_android.run(
                self.tree,
                self.stack,
                "App Daemon",
                engine="podman",
                image="myimage",
                sync=False,
                verify=False,
                out=lambda _l: None,
            )
            calls = log.read_text(encoding="utf-8").splitlines()
            # The engine records its $PWD before the arguments: a checkout path
            # that carries "verify" must not read as a verify call.
            args = [" ".join(c.split()[1:]) for c in calls]
        self.assertEqual(len([c for c in args if "verify" in c]), 0)


class TokenScopingTest(Fixture):
    """L63 (audit L61 4.3): the caller's GITHUB_TOKEN reaches the tool's repo
    sync child and no other child; the pinned apply and verify run without
    it."""

    def calls(self, engine, environ, **options):
        argv = []

        def record(run_argv, cwd=None, check=False, capture_output=False, env=None):
            argv.append(
                (
                    " ".join(str(part) for part in run_argv),
                    dict(env) if env is not None else dict(environ),
                )
            )
            return subprocess.CompletedProcess(tuple(run_argv), 0)

        def which(name):
            return "/usr/bin/repo"

        with (
            mock.patch.object(subprocess, "run", record),
            mock.patch.object(shutil, "which", which),
            mock.patch.dict(os.environ, environ, clear=True),
        ):
            use_linux_android.run(
                self.tree, self.stack, "App", engine=engine, **options
            )
        return argv

    @staticmethod
    def is_sync(command):
        return "repo sync -c" in command

    def test_the_host_apply_and_verify_children_lose_the_token(self):
        calls = self.calls("host", {"GITHUB_TOKEN": "caller-token"})
        sync = [env for command, env in calls if self.is_sync(command)]
        other = [env for command, env in calls if not self.is_sync(command)]
        self.assertEqual(1, len(sync), [command for command, _ in calls])
        self.assertGreaterEqual(len(other), 2)
        self.assertEqual("caller-token", sync[0].get("GITHUB_TOKEN"))
        for env in other:
            self.assertNotIn("GITHUB_TOKEN", env)

    def test_the_container_apply_and_verify_children_lose_the_token(self):
        calls = self.calls("podman", {"GITHUB_TOKEN": "caller-token"})
        self.assertGreaterEqual(len(calls), 3)
        for command, env in calls:
            tokens = tuple(command.split())
            if self.is_sync(command):
                index = tokens.index("GITHUB_TOKEN")
                self.assertEqual("-e", tokens[index - 1])
                self.assertNotIn("caller-token", tokens)
            else:
                self.assertEqual("caller-token", env.get("GITHUB_TOKEN"))
                self.assertNotIn("GITHUB_TOKEN", tokens)

    def test_no_token_is_forwarded_when_the_caller_supplies_none(self):
        for engine in ("host", "podman"):
            calls = self.calls(engine, {})
            self.assertGreaterEqual(len(calls), 3)
            for command, env in calls:
                self.assertNotIn("GITHUB_TOKEN", env)
                self.assertNotIn("GITHUB_TOKEN", tuple(command.split()))


class MainTest(Fixture):
    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = use_linux_android.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_usage_error(self):
        code, _, err = self.call()
        self.assertEqual(code, 2)
        self.assertIn("--tree and --stack are required", err)

    def test_success_on_the_host(self):
        code, out, err = self.call(
            "--tree",
            str(self.tree),
            "--stack",
            str(self.stack),
            "--sources",
            "App Daemon",
            "--no-sync",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("use_linux_android:", out)

    def test_failure_returns_one(self):
        code, _, err = self.call(
            "--tree",
            str(self.tree),
            "--stack",
            str(self.stack),
            "--sources",
            "NoSuch",
            "--no-sync",
            "--no-verify",
        )
        self.assertEqual(code, 1)
        self.assertIn("no source named NoSuch", err)

    def test_entry_point(self):
        argv = [
            "use_linux_android.py",
            "--tree",
            str(self.tree),
            "--stack",
            str(self.stack),
            "--sources",
            "App Daemon",
            "--no-sync",
            "--no-verify",
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as exited,
        ):
            runpy.run_path(
                str(ROOT / "tools/use_linux_android.py"), run_name="__main__"
            )
        self.assertEqual(exited.exception.code, 0)


class AssetModuleTest(Fixture):
    """The asset module of the contract: no manifest, no sync, the options go through."""

    def setUp(self):
        super().setUp()
        contract_file = self.stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        contract["modules"] = [
            {
                "name": "branding",
                "description": "the caller's own branding",
                "sources": [],
                "files": ["modules/branding/README.md"],
            }
        ]
        contract_file.write_text(json.dumps(contract), encoding="utf-8")
        (self.stack / "modules/branding").mkdir(parents=True)
        (self.stack / "modules/branding/README.md").write_text(
            "# branding\n", encoding="utf-8"
        )
        self.recovery = self.tree / "bootable/recovery"
        (self.recovery / "recovery_ui").mkdir(parents=True)
        (self.recovery / "recovery_ui/screen_ui.cpp").write_text(
            "void ScreenRecoveryUI::SetColor(UIElement e) const {\n}\n",
            encoding="utf-8",
        )
        git("init", "-q", ".", cwd=self.recovery)
        git("add", "-A", cwd=self.recovery)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "base",
            cwd=self.recovery,
        )

    def run_asset(self, **kwargs):
        out = io.StringIO()
        options = {
            "engine": "host",
            "sync": False,
            "module": "branding",
            "out": out.write,
        }
        options.update(kwargs)
        use_linux_android.run(self.tree, self.stack, **options)
        return out.getvalue()

    def test_an_asset_module_runs_without_a_manifest_or_a_sync(self):
        out = self.run_asset()
        self.assertEqual(
            sorted(p.name for p in (self.tree / ".repo/local_manifests").iterdir()),
            ["branding.xml", "caller.xml"],
        )
        self.assertIn("use_linux_android: ", out)
        self.assertIn(": branding", out)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("branding", board)
        self.assertNotIn("TARGET_BOOTANIMATION", board)

    def test_the_options_reach_the_tree(self):
        anim = self.tmp / "bootanimation.zip"
        with zipfile.ZipFile(anim, "w") as archive:
            archive.writestr("desc.txt", "10 10 1\np 0 0 p0\n")
        self.run_asset(bootanimation=str(anim))
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "TARGET_BOOTANIMATION := vendor/extra/branding/bootanimation.zip",
            board,
        )
        self.assertEqual(
            (self.tree / "vendor/extra/branding/bootanimation.zip").read_bytes(),
            anim.read_bytes(),
        )

    def test_a_container_sees_the_assets_of_the_caller(self):
        anim = self.tmp / "outside" / "bootanimation.zip"
        art = self.tmp / "outside" / "art"
        art.mkdir(parents=True)
        anim.write_bytes(b"zip")
        calls = []
        with mock.patch.object(
            use_linux_android.subprocess,
            "run",
            lambda argv, **_: calls.append(argv) or mock.Mock(returncode=0),
        ):
            self.run_asset(
                engine="podman",
                bootanimation=os.path.relpath(anim),
                recovery_images=str(art),
            )
        tools = [
            argv
            for argv in calls
            if any("integrate.py" in str(token) for token in argv)
        ]
        self.assertEqual(len(calls), 5)
        for argv in tools:
            self.assertIn(f"{anim.resolve()}:/assets/0:ro", argv)
            self.assertIn(f"{art.resolve()}:/assets/1:ro", argv)
            self.assertEqual(argv[argv.index("--bootanimation") + 1], "/assets/0")
            self.assertEqual(argv[argv.index("--recovery-images") + 1], "/assets/1")

    def test_a_missing_asset_is_refused_before_the_engine_runs(self):
        for name in ("bootanimation", "recovery_images"):
            with self.assertRaises(use_linux_android.StackError) as raised:
                self.run_asset(**{name: str(self.tmp / "absent")})
            self.assertIn("no such file or directory", str(raised.exception))

    def test_the_picture_and_colour_options_reach_the_tools(self):
        art = self.tmp / "art"
        art.mkdir()
        calls = []
        with mock.patch.object(
            use_linux_android.subprocess,
            "run",
            lambda argv, **_: calls.append(argv) or mock.Mock(returncode=0),
        ):
            self.run_asset(recovery_images=str(art), recovery_colors="HEADER=#111111")
        tools = [
            argv
            for argv in calls
            if any("integrate.py" in str(token) for token in argv)
        ]
        for argv in tools:
            self.assertEqual(argv[argv.index("--recovery-images") + 1], str(art))
            self.assertEqual(
                argv[argv.index("--recovery-colors") + 1], "HEADER=#111111"
            )

    def test_the_diagnostics_directory_reaches_the_tools(self):
        root = self.tmp / "diag"
        (root / "packages/apps/SetupWizard").mkdir(parents=True)
        calls = []
        with mock.patch.object(
            use_linux_android.subprocess,
            "run",
            lambda argv, **_: calls.append(argv) or mock.Mock(returncode=0),
        ):
            self.run_asset(diagnostics=str(root))
        tools = [
            argv
            for argv in calls
            if any("integrate.py" in str(token) for token in argv)
        ]
        self.assertTrue(tools, calls)
        for argv in tools:
            self.assertEqual(argv[argv.index("--diagnostics") + 1], str(root))

    def test_the_sources_of_an_asset_module_are_refused(self):
        with self.assertRaises(use_linux_android.StackError) as raised:
            self.run_asset(sources="App")
        self.assertIn("has no sources", str(raised.exception))


class ModulesPlanTest(unittest.TestCase):
    """The --modules plan: every declared module, or the named ones (L31)."""

    def build_stack(self, contract):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name)
        (stack / "contract").mkdir()
        (stack / "contract/interfaces.json").write_text(
            json.dumps(contract), encoding="utf-8"
        )
        return stack

    def modules_stack(self):
        stack = self.build_stack(
            {
                "sources": {
                    "App": {"url": "u", "commit": "0" * 40, "path": "apps/App"}
                },
                "modules": [
                    {
                        "name": "alpha",
                        "description": "a",
                        "sources": ["App"],
                        "patches": "modules/alpha/patches",
                        "files": ["modules/alpha/README.md"],
                    },
                    {
                        "name": "beta",
                        "description": "b",
                        "sources": [],
                        "files": ["modules/beta/README.md"],
                    },
                ],
            }
        )
        (stack / "modules/alpha/patches").mkdir(parents=True)
        (stack / "modules/beta").mkdir()
        (stack / "modules/alpha/README.md").write_text("x\n", encoding="utf-8")
        (stack / "modules/beta/README.md").write_text("x\n", encoding="utf-8")
        return stack

    def test_empty_modules_picks_every_declared_module(self):
        stack = self.modules_stack()
        self.assertEqual(
            use_linux_android.plan_modules(stack, "alpha", "", ""),
            [
                ("alpha", stack / "modules/alpha/patches", ["App"], True, False),
                ("beta", None, [], True, False),
            ],
        )

    def test_named_modules_keep_their_order(self):
        stack = self.modules_stack()
        self.assertEqual(
            use_linux_android.plan_modules(stack, "alpha", "", "beta alpha"),
            [
                ("beta", None, [], True, False),
                ("alpha", stack / "modules/alpha/patches", ["App"], True, False),
            ],
        )

    def test_unknown_module_is_refused(self):
        stack = self.modules_stack()
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.plan_modules(stack, "alpha", "", "gamma")
        self.assertIn("no module named gamma", str(raised.exception))

    def test_sources_with_modules_are_refused(self):
        stack = self.modules_stack()
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.plan_modules(stack, "alpha", "App", "alpha")
        self.assertIn("--sources restricts one module", str(raised.exception))

    def test_a_broken_contract_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stack = Path(tmp.name)
        (stack / "contract").mkdir()
        (stack / "contract/interfaces.json").write_text("{", encoding="utf-8")
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.plan_modules(stack, "alpha", "", "alpha")
        self.assertIn("interfaces.json:", str(raised.exception))

    def test_modules_on_a_contract_without_modules_are_refused(self):
        stack = self.build_stack({"sources": {}})
        with self.assertRaises(use_linux_android.StackError) as raised:
            use_linux_android.plan_modules(stack, "linux", "", "alpha")
        self.assertIn("declares no module", str(raised.exception))

    def test_sources_only_contract_stays_a_single_unnamed_entry(self):
        stack = self.build_stack(
            {"sources": {"App": {"url": "u", "commit": "0" * 40, "path": "apps/App"}}}
        )
        self.assertEqual(
            use_linux_android.plan_modules(stack, "linux", "App"),
            [("linux", None, ["App"], False, False)],
        )


class ModulesRunTest(Fixture):
    """A contract that declares modules: the run integrates them per module."""

    def setUp(self):
        super().setUp()
        stack = self.stack
        (stack / "modules/both/patches/App").mkdir(parents=True)
        shutil.copy(
            stack / "patches/App/0001-app-readme.patch",
            stack / "modules/both/patches/App/0001-app-readme.patch",
        )
        (stack / "modules/both/README.md").write_text("both\n", encoding="utf-8")
        (stack / "modules/both/manifest.xml").write_text(
            "<manifest />\n", encoding="utf-8"
        )
        contract_file = stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        contract["modules"] = [
            {
                "name": "both",
                "description": "App and Daemon",
                "sources": ["App", "Daemon"],
                "patches": "modules/both/patches",
                "files": [
                    "modules/both/README.md",
                    "modules/both/manifest.xml",
                ],
            }
        ]
        contract_file.write_text(json.dumps(contract), encoding="utf-8")

    def run_tool(self, **kwargs):
        out = io.StringIO()
        options = {"sync": False, "out": out.write}
        options.update(kwargs)
        use_linux_android.run(self.tree, self.stack, "", **options)
        return out.getvalue()

    def test_the_assets_apply_to_a_single_module_only(self):
        """The caller's asset options cannot mix into several modules."""
        stack = self.stack
        (stack / "modules/also/patches/App").mkdir(parents=True)
        shutil.copy(
            stack / "modules/both/patches/App/0001-app-readme.patch",
            stack / "modules/also/patches/App/0001-app-readme.patch",
        )
        shutil.copy(stack / "modules/both/README.md", stack / "modules/also/README.md")
        shutil.copy(
            stack / "modules/both/manifest.xml", stack / "modules/also/manifest.xml"
        )
        contract_file = stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        also = dict(contract["modules"][0])
        also["name"] = "also"
        also["files"] = [
            relative.replace("modules/both", "modules/also")
            for relative in also["files"]
        ]
        also["patches"] = also["patches"].replace("modules/both", "modules/also")
        contract["modules"].append(also)
        contract_file.write_text(json.dumps(contract), encoding="utf-8")
        anim = self.tmp / "bootanimation.zip"
        anim.write_bytes(b"zip")
        with self.assertRaises(use_linux_android.StackError) as raised:
            self.run_tool(modules_text="both also", bootanimation=str(anim))
        self.assertIn("the caller's assets apply to one module", str(raised.exception))

    def test_the_platform_policy_sets_apply_before_the_module_tooling(self):
        """A module carrying platform patches applies before the others.

        The sets are the base layer of system/sepolicy: a module tool that
        patches the policy itself (the apps module and its neverallow patch)
        stacks on top of them, and platform_patches refuses a set whose files
        carry a modification no set explains.
        """
        stack = self.stack
        (stack / "modules/polf").mkdir()
        for relative in ("README.md", "manifest.xml"):
            shutil.copy(
                stack / f"modules/both/{relative}",
                stack / f"modules/polf/{relative}",
            )
        shutil.copytree(stack / "modules/both/patches", stack / "modules/polf/patches")
        carrier = stack / "modules/polf/platform-patches"
        carrier.mkdir(parents=True)
        (carrier / "0001-policy.patch").write_text(
            "\n".join(POLICY_PATCH) + "\n", encoding="utf-8"
        )
        contract_file = stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        polf = dict(contract["modules"][0])
        polf["name"] = "polf"
        polf["files"] = [
            relative.replace("modules/both", "modules/polf")
            for relative in polf["files"]
        ]
        polf["patches"] = polf["patches"].replace("modules/both", "modules/polf")
        polf["files"].append("modules/polf/platform-patches/0001-policy.patch")
        contract["modules"].append(polf)
        contract_file.write_text(json.dumps(contract), encoding="utf-8")
        log = self.tmp / "order.log"
        bindir = self.tmp / "bin-podman"
        bindir.mkdir()
        engine = bindir / "podman"
        engine.write_text(
            "#!/bin/sh\n"
            "{ printf '%s' \"$PWD\"; for a in \"$@\"; do printf ' %s' \"$a\"; done; printf '\\n'; } >> "
            + str(log)
            + "\n",
            encoding="utf-8",
        )
        engine.chmod(0o755)
        env = {"PATH": str(bindir) + os.pathsep + os.environ["PATH"]}
        with mock.patch.dict(os.environ, env):
            self.run_tool(
                modules_text="both polf",
                engine="podman",
                image="animage",
                verify=False,
            )
        calls = log.read_text(encoding="utf-8").splitlines()
        polf_apply = min(
            index
            for index, call in enumerate(calls)
            if "integrate.py apply" in call and "--module polf" in call
        )
        both_apply = max(
            index
            for index, call in enumerate(calls)
            if "integrate.py apply" in call and "--module both" in call
        )
        self.assertLess(polf_apply, both_apply, "\n".join(calls))

    def test_modules_run_writes_the_module_manifest_and_the_patch(self):
        out = self.run_tool(modules_text="both")
        manifest = self.tree / ".repo/local_manifests/both.xml"
        self.assertTrue(manifest.exists(), list(manifest.parent.iterdir()))
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "app\npatched\n",
        )
        self.assertIn("both: App, Daemon", out)

    def test_manifest_only_runs_the_manifest_and_nothing_else(self):
        log = self.tmp / "manifest-only.log"
        bindir = self.tmp / "bin-manifest"
        bindir.mkdir()
        engine = bindir / "podman"
        engine.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {log}\nexit 0\n",
            encoding="utf-8",
        )
        engine.chmod(0o755)
        env = {"PATH": str(bindir) + os.pathsep + os.environ["PATH"]}
        with mock.patch.dict(os.environ, env):
            self.run_tool(modules_text="both", manifest_only=True, engine="podman")
        calls = log.read_text(encoding="utf-8").splitlines()
        joined = "\n".join(calls)
        self.assertIn("local_manifest.py", joined)
        self.assertIn("patchset.py restore", joined)
        self.assertNotIn("integrate.py", joined)

    def test_manifest_only_on_the_host_does_not_apply(self):
        out = self.run_tool(modules_text="both", manifest_only=True)
        self.assertTrue((self.tree / ".repo/local_manifests/both.xml").exists())
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "app\n",
        )
        self.assertIn("both: App, Daemon", out)

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = use_linux_android.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_modules_flag_of_the_cli(self):
        code, out, err = self.call(
            "--tree",
            str(self.tree),
            "--stack",
            str(self.stack),
            "--modules",
            "both",
            "--no-sync",
            "--no-verify",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("both: App, Daemon", out)

    def test_manifest_only_flag_of_the_cli(self):
        code, _out, err = self.call(
            "--tree",
            str(self.tree),
            "--stack",
            str(self.stack),
            "--modules",
            "both",
            "--manifest-only",
        )
        self.assertEqual(code, 0, err)
        self.assertTrue((self.tree / ".repo/local_manifests/both.xml").exists())
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "app\n",
        )


class AppsFixture(Fixture):
    """A contract with a generator module (the apps module of the ROM) and a
    plain module besides it: the shapes the ROM run feeds (ROM run
    51881721606's follow-up)."""

    def setUp(self):
        super().setUp()
        stack = self.stack
        (stack / "modules/other/patches/App").mkdir(parents=True)
        shutil.copy(
            stack / "patches/App/0001-app-readme.patch",
            stack / "modules/other/patches/App/0001-app-readme.patch",
        )
        (stack / "modules/other/README.md").write_text("other\n", encoding="utf-8")
        (stack / "modules/other/manifest.xml").write_text(
            "<manifest />\n", encoding="utf-8"
        )
        (stack / "modules/store").mkdir()
        (stack / "modules/store/README.md").write_text("store\n", encoding="utf-8")
        (stack / "modules/store/manifest.xml").write_text(
            "<manifest />\n", encoding="utf-8"
        )
        contract_file = stack / "contract/interfaces.json"
        contract = json.loads(contract_file.read_text(encoding="utf-8"))
        contract["modules"] = [
            {
                "name": "store",
                "description": "the generator module",
                "sources": [],
                "files": [
                    "modules/store/README.md",
                    "modules/store/manifest.xml",
                ],
                "options": {
                    "abi": {"description": "the target abi", "default": "auto"}
                },
                "generator": "apps",
            },
            {
                "name": "other",
                "description": "App and Daemon",
                "sources": ["App", "Daemon"],
                "patches": "modules/other/patches",
                "files": [
                    "modules/other/README.md",
                    "modules/other/manifest.xml",
                ],
            },
        ]
        contract_file.write_text(json.dumps(contract), encoding="utf-8")

    def run_recorded(self, **kwargs):
        """Run the driver behind a stub engine; return the recorded calls."""
        log = self.tmp / "engine.log"
        bindir = self.tmp / "bin-store"
        bindir.mkdir()
        engine = bindir / "podman"
        engine.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + str(log) + "\nexit 0\n",
            encoding="utf-8",
        )
        engine.chmod(0o755)
        env = {"PATH": str(bindir) + os.pathsep + os.environ["PATH"]}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env):
            use_linux_android.run(
                self.tree,
                self.stack,
                "",
                sync=False,
                out=out.write,
                engine="podman",
                **kwargs,
            )
        return log.read_text(encoding="utf-8").splitlines()


class AppsDeclarationRunTest(AppsFixture):
    """The apps declaration travels to the generator module only."""

    def test_the_store_json_reaches_only_the_generator_module(self):
        calls = self.run_recorded(
            apps='{"sources": [], "apps": [], "shizuku": true}',
            modules_text="store other",
        )
        store = [line for line in calls if "--module store" in line]
        other = [line for line in calls if "--module other" in line]
        self.assertTrue(store, calls)
        self.assertTrue(other, calls)
        self.assertTrue(
            [line for line in store if "--apps" in line],
            "the generator module lost the apps declaration",
        )
        self.assertFalse(
            [line for line in other if "--apps" in line],
            "a module that is no generator received the apps declaration",
        )

    def test_the_single_generator_module_keeps_the_declaration(self):
        calls = self.run_recorded(
            module="store",
            apps='{"sources": [], "apps": [], "shizuku": true}',
        )
        self.assertTrue(
            [line for line in calls if "--apps" in line],
            "the single generator module lost the apps declaration",
        )

    def test_an_empty_store_json_reaches_nobody(self):
        calls = self.run_recorded(apps="", modules_text="store")
        self.assertFalse([line for line in calls if "--apps" in line])


class AppsPlanTest(AppsFixture):
    """plan_modules carries the generator flag per module."""

    def test_the_plan_carries_the_generator_flag_per_module(self):
        plan = use_linux_android.plan_modules(self.stack, "store", "", "store other")
        self.assertEqual((plan[0][0], plan[0][4]), ("store", True))
        self.assertEqual((plan[1][0], plan[1][4]), ("other", False))

    def test_the_single_named_generator_module_carries_the_flag(self):
        plan = use_linux_android.plan_modules(self.stack, "store", "")
        self.assertEqual((plan[0][0], plan[0][4]), ("store", True))

    def test_the_unnamed_source_run_carries_no_flag(self):
        (self.stack / "contract/interfaces.json").write_text(
            json.dumps({"sources": self.contract}), encoding="utf-8"
        )
        plan = use_linux_android.plan_modules(self.stack, "App", "App")
        self.assertFalse(plan[0][3])
        self.assertFalse(plan[0][4])
