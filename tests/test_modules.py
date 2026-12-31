# SPDX-License-Identifier: Apache-2.0
"""Extension modules: the contract declaration, a fake tree with two modules
installed one at a time, the idempotent rerun and the unknown-module refusal."""

import contextlib
import importlib.util
import io
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
SPEC = importlib.util.spec_from_file_location("modules", TOOLS / "module_registry.py")
assert SPEC is not None and SPEC.loader is not None
modules = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(modules)
INT = importlib.util.spec_from_file_location("integrate", TOOLS / "integrate.py")
assert INT is not None and INT.loader is not None
integrate = importlib.util.module_from_spec(INT)
INT.loader.exec_module(integrate)
PS = importlib.util.spec_from_file_location("patchset", TOOLS / "patchset.py")
assert PS is not None and PS.loader is not None
patchset = importlib.util.module_from_spec(PS)
PS.loader.exec_module(patchset)
LM = importlib.util.spec_from_file_location(
    "local_manifest", TOOLS / "local_manifest.py"
)
assert LM is not None and LM.loader is not None
local_manifest = importlib.util.module_from_spec(LM)
LM.loader.exec_module(local_manifest)
UL = importlib.util.spec_from_file_location(
    "use_linux_android", TOOLS / "use_linux_android.py"
)
assert UL is not None and UL.loader is not None
use_linux_android = importlib.util.module_from_spec(UL)
UL.loader.exec_module(use_linux_android)

APP_BP = """android_app {
    name: "App",
    system_ext_specific: true,
    privileged: true,
}
"""
DAEMON_BP = """cc_binary {
    name: "daemon",
    system_ext_specific: true,
    init_rc: ["daemon.rc"],
}
"""
FRAGMENT = "".join(
    f"{option}=y\n"
    for option in (
        "CONFIG_USER_NS",
        "CONFIG_PID_NS",
        "CONFIG_POSIX_MQUEUE",
        "CONFIG_IPC_NS",
        "CONFIG_CGROUP_PIDS",
        "CONFIG_SECURITY_LANDLOCK",
    )
)


def git(*args, cwd):
    done = subprocess.run(
        ["git", *args], check=False, cwd=str(cwd), capture_output=True, text=True
    )
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


def run_tool(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def _joined_policy_lines(patch):
    """Added lines of the patch's .te files that hold more than one statement."""
    policy = False
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("+++ "):
            policy = line.endswith(".te")
            continue
        body = line[1:]
        added = policy and line.startswith("+") and not body.startswith("#")
        if added and (body.startswith("+") or ";+" in body):
            yield line


class ModulePolicyPatchTest(unittest.TestCase):
    def test_joined_rules_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            patch = Path(directory) / "joined.patch"
            patch.write_text(
                "+++ b/private/a.te\n+allow a b:file r;+allow a c:file r;\n+allow a d:file r;\n",
                encoding="utf-8",
            )
            self.assertEqual(
                list(_joined_policy_lines(patch)),
                ["+allow a b:file r;+allow a c:file r;"],
            )

    """ROM run 52192938499: a new .te file whose rules were joined with '+' on one line
    applies with git and only fails hours later in checkpolicy."""

    def test_no_added_policy_line_holds_two_statements(self):
        patches = sorted((ROOT / "modules").glob("*/**/*.patch"))
        self.assertTrue(patches)
        broken = [
            f"{patch.name}: {line[:60]}"
            for patch in patches
            for line in _joined_policy_lines(patch)
        ]
        self.assertEqual(broken, [])


class FakeRepo(unittest.TestCase):
    """A repository with two declared modules, demo and other, and a synced tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
        (extra / "BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )
        self.sources = {}
        for path in ("apps/App", "apps/Daemon", "apps/App2", "apps/Daemon2"):
            self.sources[path.rsplit("/", 1)[1]] = self.make_source(path)
        self.sources["Orphan"] = {
            "url": "https://example.invalid/owner/Orphan",
            "commit": "b" * 40,
            "path": "apps/Orphan",
        }
        self.contract = {"version": 1, "sources": self.sources}
        self.write_modules()
        self.modules_dir = self.repo / "modules"
        for name, source in (
            ("demo", "App"),
            ("other", "App2"),
        ):
            self.make_patch(name, source)
        (self.repo / "contract").mkdir(parents=True)
        self.contract_path = self.repo / "contract/interfaces.json"
        self.contract_path.write_text(json.dumps(self.contract), encoding="utf-8")

    def make_source(self, path):
        dest = self.tree / path
        dest.mkdir(parents=True)
        (dest / "Android.bp").write_text(
            APP_BP if "App" in path else DAEMON_BP, encoding="utf-8"
        )
        (dest / "README.md").write_text("base\n", encoding="utf-8")
        if "Daemon" in path:
            (dest / "sepolicy/private").mkdir(parents=True)
            (dest / "sepolicy/private/file_contexts").write_text(
                "x\n", encoding="utf-8"
            )
        git("init", "-q", ".", cwd=dest)
        git("add", "-A", cwd=dest)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b", cwd=dest)
        commit = git("rev-parse", "HEAD", cwd=dest)
        return {
            "url": f"https://example.invalid/owner/{path.rsplit('/', 1)[1]}",
            "commit": commit,
            "path": path,
        }

    def make_patch(self, module, source):
        dest = self.tree / self.sources_source(source)["path"]
        patch = self.modules_dir / module / "patches" / source / f"0001-{source}.patch"
        patch.parent.mkdir(parents=True, exist_ok=True)
        readme = dest / "README.md"
        readme.write_text("patched\n", encoding="utf-8")
        git("diff", f"--output={patch}", "--", "README.md", cwd=dest)
        git("checkout", "--", "README.md", cwd=dest)

    def sources_source(self, source):
        return self.contract["sources"][source]

    def write_modules(self):
        modules_dir = self.repo / "modules"
        for name in ("demo", "other"):
            base = modules_dir / name
            (base / "overlay/kernel").mkdir(parents=True, exist_ok=True)
            (base / "README.md").write_text(f"# {name}\n", encoding="utf-8")
            (base / "manifest.xml").write_text(
                "<manifest></manifest>\n", encoding="utf-8"
            )
            (base / "overlay/BoardConfigExtra.mk").write_text(
                "# board\n", encoding="utf-8"
            )
            (base / "overlay/kernel" / f"{name}.config").write_text(
                FRAGMENT, encoding="utf-8"
            )
        self.contract["modules"] = [
            {
                "name": "demo",
                "description": "demo module",
                "sources": ["App", "Daemon"],
                "patches": "modules/demo/patches",
                "files": [
                    "modules/demo/README.md",
                    "modules/demo/manifest.xml",
                    "modules/demo/overlay/BoardConfigExtra.mk",
                    "modules/demo/overlay/kernel/demo.config",
                ],
            },
            {
                "name": "other",
                "description": "other module",
                "sources": ["App2", "Daemon2"],
                "patches": "modules/other/patches",
                "files": [
                    "modules/other/README.md",
                    "modules/other/manifest.xml",
                    "modules/other/overlay/BoardConfigExtra.mk",
                ],
            },
        ]

    def call_integrate(self, *args):
        return run_tool(integrate, [*args, "--contract", str(self.contract_path)])


class DeclarationTest(FakeRepo):
    def test_check_accepts_the_two_modules(self):
        code, out, err = run_tool(
            modules, ["--contract", str(self.contract_path), "check"]
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 module(s): demo, other", out)

    def test_validate_refuses_every_malformed_declaration(self):
        base = json.loads(json.dumps(self.contract))
        root = self.repo
        bad_cases = [
            (lambda c: c.pop("sources"), "no sources"),
            (lambda c: c.pop("modules"), "modules must be a non-empty list"),
            (
                lambda c: c.__setitem__("modules", []),
                "modules must be a non-empty list",
            ),
            (lambda c: c["modules"].__setitem__(0, "x"), "not an object"),
            (lambda c: c["modules"][0].pop("files"), "must declare exactly"),
            (lambda c: c["modules"][1].__setitem__("name", "demo"), "declared twice"),
            (lambda c: c["modules"][1].__setitem__("name", "bad name"), "not [A-Za-z]"),
            (lambda c: c["modules"][0].__setitem__("description", ""), "non-empty"),
            (lambda c: c["modules"][0]["sources"].append("App"), "listed twice"),
            (lambda c: c["modules"][0]["sources"].append("Nope"), "unknown source"),
            (
                lambda c: c["modules"][0].__setitem__("sources", "App"),
                "sources must be a list of source names",
            ),
            (
                lambda c: c["modules"][0].__setitem__("sources", []),
                "without sources declares no patches",
            ),
            (
                lambda c: c["modules"][0].__setitem__("patches", "patches"),
                "patches must be",
            ),
            (lambda c: c["modules"][0].__setitem__("patches", "../x"), "relative path"),
            (
                lambda c: c["modules"][1].pop("patches"),
                "must declare exactly",
            ),
            (
                lambda c: c["modules"][0].__setitem__("files", "x"),
                "files must be a list",
            ),
            (lambda c: c["modules"][0].__setitem__("files", ["../x"]), "relative path"),
            (
                lambda c: c["modules"][0]["files"].append("modules/other/README.md"),
                "outside modules/demo",
            ),
            (
                lambda c: c["modules"][0]["files"].append("modules/demo/README.md"),
                "listed twice",
            ),
            (
                lambda c: c["modules"][0]["files"].append("modules/demo/absent"),
                "missing",
            ),
            (
                lambda c: c["modules"][0]["files"].append(
                    "modules/demo/overlay/kernel/second.config"
                ),
                "kernel fragments",
            ),
        ]
        (self.repo / "modules/demo/overlay/kernel/second.config").write_text(
            FRAGMENT, encoding="utf-8"
        )
        for mutate, expected in bad_cases:
            contract = json.loads(json.dumps(base))
            mutate(contract)
            with self.subTest(expected=expected):
                with self.assertRaises(modules.ModuleError) as caught:
                    modules.validate(contract, root, "contract")
                self.assertIn(expected, str(caught.exception))

    def test_missing_patch_directory_and_foreign_patch_set_are_refused(self):
        (self.repo / "modules/demo/patches/Stray").mkdir(parents=True)
        with self.assertRaises(modules.ModuleError) as caught:
            modules.load(self.contract_path)
        self.assertIn("Stray is not a source of the module", str(caught.exception))
        shutil.rmtree(self.repo / "modules/demo/patches")
        with self.assertRaises(modules.ModuleError) as caught:
            modules.load(self.contract_path)
        self.assertIn("patch directory", str(caught.exception))

    def test_load_handles_missing_plain_and_broken_contracts(self):
        with self.assertRaises(modules.ModuleError):
            modules.load(self.tmp / "absent.json")
        broken = self.tmp / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with self.assertRaises(modules.ModuleError):
            modules.load(broken)
        plain = self.tmp / "plain.json"
        plain.write_text(json.dumps({"sources": {}}), encoding="utf-8")
        self.assertEqual(modules.load(plain), {})
        self.assertEqual(modules.contract_root(plain), self.tmp)
        self.assertEqual(modules.contract_root(self.contract_path), self.repo)

    def test_get_kernel_fragment_and_main_errors(self):
        declared = modules.load(self.contract_path)
        self.assertEqual(modules.get(declared, "demo")["name"], "demo")
        with self.assertRaises(modules.ModuleError) as caught:
            modules.get(declared, "nope")
        self.assertIn("no module named nope", str(caught.exception))
        with self.assertRaises(modules.ModuleError) as caught:
            modules.get({}, "nope")
        self.assertIn("declared: none", str(caught.exception))
        self.assertEqual(modules.kernel_fragment(declared["demo"]).name, "demo.config")
        self.assertIsNone(modules.kernel_fragment(declared["other"]))
        plain = self.tmp / "plain.json"
        plain.write_text(json.dumps({"sources": {}}), encoding="utf-8")
        code, _, err = run_tool(modules, ["--contract", str(plain), "check"])
        self.assertEqual(code, 2)
        self.assertIn("no modules declared", err)


class InstallModuleTest(FakeRepo):
    def test_install_demo_alone_writes_only_demo(self):
        code, out, err = self.call_integrate(
            "apply", str(self.tree), "--module", "demo"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("App, daemon", out)
        manifests = sorted(
            p.name for p in (self.tree / ".repo/local_manifests").iterdir()
        )
        self.assertEqual(manifests, ["demo.xml"])
        self.assertTrue((self.tree / "vendor/extra/demo/product.mk").is_file())
        self.assertFalse((self.tree / "vendor/extra/other/product.mk").exists())
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("# >>> demo", board)
        self.assertIn("TARGET_KERNEL_CONFIG += demo.config", board)
        copy = self.tree / "kernel/k/arch/arm64/configs/demo.config"
        self.assertEqual(copy.read_text(encoding="utf-8"), FRAGMENT)
        self.assertEqual(
            (self.tree / "apps/App/README.md").read_text(encoding="utf-8"),
            "patched\n",
        )
        self.assertEqual(
            (self.tree / "apps/App2/README.md").read_text(encoding="utf-8"),
            "base\n",
        )
        code, _, err = self.call_integrate("verify", str(self.tree), "--module", "demo")
        self.assertEqual((code, err), (0, ""), err)

    def test_rerun_is_idempotent(self):
        self.assertEqual(
            self.call_integrate("apply", str(self.tree), "--module", "demo")[0], 0
        )
        before = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "demo")
        self.assertEqual((code, err), (0, ""), err)
        after = {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        self.assertEqual(before, after)

    def test_other_module_installs_without_kernel_fragment(self):
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "other")
        self.assertEqual((code, err), (0, ""), err)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("# >>> other", board)
        self.assertNotIn("TARGET_KERNEL_CONFIG", board)
        self.assertTrue((self.tree / ".repo/local_manifests/other.xml").is_file())
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "other"
        )
        self.assertEqual((code, err), (0, ""), err)

    def test_unknown_module_and_ambiguous_selection_are_refused(self):
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "nope")
        self.assertEqual(code, 2)
        self.assertIn(
            "no module named nope in the contract (declared: demo, other)", err
        )
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "demo", "--source", "App"
        )
        self.assertEqual(code, 2)
        self.assertIn("not both", err)
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--source", "App", "--source", "App2"
        )
        self.assertEqual(code, 2)
        self.assertIn("span several modules (demo, other)", err)
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--source", "App", "--source", "Orphan"
        )
        self.assertEqual(code, 2)
        self.assertIn("not all sources of module demo", err)
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--source", "Orphan"
        )
        self.assertEqual(code, 2)
        self.assertNotIn("span several modules", err)

    def test_sources_of_one_module_select_it(self):
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--source", "App", "--source", "Daemon"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertTrue((self.tree / ".repo/local_manifests/demo.xml").is_file())

    def test_verify_reports_a_stale_tree(self):
        self.call_integrate("apply", str(self.tree), "--module", "demo")
        (self.tree / "vendor/extra/demo/product.mk").write_text("x\n", encoding="utf-8")
        (self.tree / "vendor/extra/BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )
        code, _, err = self.call_integrate("verify", str(self.tree), "--module", "demo")
        self.assertEqual(code, 1)
        self.assertIn("does not match the modules", err)
        self.assertIn("block is missing", err)

    def test_legacy_contract_without_modules_needs_sources(self):
        legacy = self.tmp / "legacy.json"
        legacy.write_text(
            json.dumps({"sources": self.contract["sources"]}), encoding="utf-8"
        )
        code, _, err = run_tool(
            integrate, ["apply", str(self.tree), "--contract", str(legacy)]
        )
        self.assertEqual(code, 2)
        self.assertIn("declares no modules", err)
        selection = integrate.select(
            str(legacy), "", ["App", "Daemon"], str(self.tmp / "patches")
        )
        self.assertEqual(selection.module, "linux")
        self.assertTrue(selection.fragment.name.endswith("container.config"))


class ManifestPatchsetTest(FakeRepo):
    def test_local_manifest_module_selection(self):
        code, out, err = run_tool(
            local_manifest,
            [
                "--contract",
                str(self.contract_path),
                "--module",
                "demo",
                "--output",
                str(self.tmp / "demo.xml"),
            ],
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("2 project(s)", out)
        text = (self.tmp / "demo.xml").read_text(encoding="utf-8")
        self.assertIn('path="apps/App"', text)
        self.assertNotIn('path="apps/App2"', text)
        (self.repo / "modules/demo/manifest.xml").write_text(text, encoding="utf-8")
        code, out, err = run_tool(
            local_manifest,
            ["--contract", str(self.contract_path), "--module", "demo", "--check"],
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches the contract", out)
        code, _, err = run_tool(
            local_manifest,
            [
                "--contract",
                str(self.contract_path),
                "--module",
                "demo",
                "--source",
                "App",
            ],
        )
        self.assertEqual(code, 2)
        self.assertIn("not both", err)
        code, _, err = run_tool(
            local_manifest, ["--contract", str(self.contract_path), "--module", "nope"]
        )
        self.assertEqual(code, 2)
        self.assertIn("no module named nope", err)
        legacy = self.tmp / "legacy.json"
        legacy.write_text(
            json.dumps({"sources": self.contract["sources"]}), encoding="utf-8"
        )
        code, _, err = run_tool(
            local_manifest,
            [
                "--contract",
                str(legacy),
                "--module",
                "demo",
                "--output",
                str(self.tmp / "x.xml"),
            ],
        )
        self.assertEqual(code, 2)
        self.assertIn("declares no modules", err)

    def test_patchset_reads_every_module_directory(self):
        code, out, err = run_tool(
            patchset, ["check", "--contract", str(self.contract_path)]
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("2 patch set(s)", out)
        legacy = self.tmp / "legacy.json"
        legacy.write_text(
            json.dumps({"sources": self.contract["sources"]}), encoding="utf-8"
        )
        code, _, err = run_tool(patchset, ["check", "--contract", str(legacy)])
        self.assertEqual(code, 2)
        self.assertIn("no modules declared; pass --patches DIR", err)
        dup = json.loads(json.dumps(self.contract))
        dup["modules"].append(
            {
                "name": "third",
                "description": "dup",
                "sources": ["App"],
                "patches": "modules/third/patches",
                "files": [],
            }
        )
        (self.repo / "modules/third/patches/App").mkdir(parents=True)
        shutil.copy(
            self.repo / "modules/demo/patches/App/0001-App.patch",
            self.repo / "modules/third/patches/App/0001-App.patch",
        )
        dup_path = self.repo / "contract/dup.json"
        dup_path.write_text(json.dumps(dup), encoding="utf-8")
        code, _, err = run_tool(patchset, ["check", "--contract", str(dup_path)])
        self.assertEqual(code, 1)
        self.assertIn("patch sets of several modules", err)


class GitHelperTest(FakeRepo):
    def test_git_failure_is_an_assertion(self):
        with self.assertRaisesRegex(AssertionError, "git rev-parse"):
            git("rev-parse", "--verify", "refs/heads/missing", cwd=self.repo)


class UseModuleTest(FakeRepo):
    def setUp(self):
        super().setUp()
        self.stack = self.tmp / "stack"
        shutil.copytree(TOOLS, self.stack / "tools")
        (self.stack / "contract").mkdir()
        shutil.copy(self.contract_path, self.stack / "contract/interfaces.json")
        shutil.copytree(self.repo / "modules", self.stack / "modules")

    def test_run_installs_the_chosen_module(self):
        out = io.StringIO()
        use_linux_android.run(
            self.tree, self.stack, module="demo", sync=False, out=out.write
        )
        self.assertIn("demo: App, Daemon", out.getvalue())
        self.assertTrue((self.tree / ".repo/local_manifests/demo.xml").is_file())
        self.assertTrue((self.tree / "vendor/extra/demo/product.mk").is_file())
        self.assertFalse((self.tree / "vendor/extra/other/product.mk").exists())

    def test_sources_override_module_sources(self):
        out = io.StringIO()
        use_linux_android.run(
            self.tree,
            self.stack,
            "App Daemon",
            module="demo",
            sync=False,
            out=out.write,
        )
        self.assertIn("demo: App, Daemon", out.getvalue())

    def test_unknown_and_bad_module_are_refused(self):
        for module, expected in (
            ("nope", "no module named nope"),
            ("bad;name", "bad module name"),
        ):
            with self.assertRaises(use_linux_android.StackError) as caught:
                use_linux_android.run(
                    self.tree,
                    self.stack,
                    module=module,
                    sync=False,
                    out=lambda _l: None,
                )
            self.assertIn(expected, str(caught.exception))

    def test_a_stack_without_modules_needs_sources(self):
        legacy = self.tmp / "legacy-stack"
        shutil.copytree(self.stack, legacy)
        (legacy / "modules").rename(self.tmp / "moved-modules")
        (legacy / "contract/interfaces.json").write_text(
            json.dumps({"sources": self.contract["sources"]}), encoding="utf-8"
        )
        with self.assertRaises(use_linux_android.StackError) as caught:
            use_linux_android.run(self.tree, legacy, sync=False, out=lambda _l: None)
        self.assertIn("declares no modules; pass --sources", str(caught.exception))

    def test_cli_module_option(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = use_linux_android.main(
                [
                    "--tree",
                    str(self.tree),
                    "--stack",
                    str(self.stack),
                    "--module",
                    "demo",
                    "--no-sync",
                ]
            )
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertIn("use_linux_android:", out.getvalue())


class EntryPointTest(unittest.TestCase):
    def test_modules_cli_entry_point(self):
        argv = ["module_registry.py", "check"]
        with (
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(TOOLS / "module_registry.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 0)


class RealLinuxModuleTest(unittest.TestCase):
    """The real linux module of this repository installed alone into a fake tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.stack = self.tmp / "stack"
        (self.stack / "contract").mkdir(parents=True)
        contract = json.loads(
            (ROOT / "contract/interfaces.json").read_text(encoding="utf-8")
        )
        shutil.copytree(ROOT / "modules", self.stack / "modules")
        shutil.rmtree(self.stack / "modules/linux/patches")
        (self.stack / "modules/linux/patches").mkdir()
        shutil.copytree(
            ROOT / "modules/branding",
            self.stack / "modules/branding",
            dirs_exist_ok=True,
        )
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (device / "AndroidProducts.mk").write_text(
            "PRODUCT_MAKEFILES := $(LOCAL_DIR)/board.mk\n", encoding="utf-8"
        )
        (device / "board.mk").write_text("PRODUCT_NAME := board\n", encoding="utf-8")
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
        (extra / "BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )
        blueprints = {
            "PcWayland": (
                "packages/apps/PcWayland/Android.bp",
                APP_BP.replace('name: "App"', 'name: "PcWayland"'),
            ),
            "PcTerminal": (
                "packages/apps/PcTerminal/containerd/Android.bp",
                DAEMON_BP.replace('name: "daemon"', 'name: "pc-containerd"'),
            ),
            "zstd": (
                "external/zstd/Android.bp",
                'cc_library {\n    name: "libzstd",\n}\n',
            ),
            "frameworks": (
                "frameworks/base/README.txt",
                "frameworks/base is a patch-only source: no product module.\n",
            ),
        }
        for name, (rel, text) in blueprints.items():
            dest = self.tree / contract["sources"][name]["path"]
            bp = self.tree / rel
            bp.parent.mkdir(parents=True, exist_ok=True)
            bp.write_text(text, encoding="utf-8")
            if name == "PcTerminal":
                policy = bp.parent / "sepolicy/private"
                policy.mkdir(parents=True)
                (policy / "file_contexts").write_text("x\n", encoding="utf-8")
            git("init", "-q", ".", cwd=dest)
            git("add", "-A", cwd=dest)
            git(
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-qm",
                "b",
                cwd=dest,
            )
            contract["sources"][name]["commit"] = git("rev-parse", "HEAD", cwd=dest)
        self.contract_path = self.stack / "contract/interfaces.json"
        self.contract_path.write_text(json.dumps(contract), encoding="utf-8")

    def call_integrate(self, *args):
        return run_tool(integrate, [*args, "--contract", str(self.contract_path)])

    def tree_bytes(self):
        return {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }

    def test_default_module_installs_linux_alone_and_verifies(self):
        code, out, err = self.call_integrate("apply", str(self.tree))
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("PcWayland, pc-containerd", out)
        manifests = sorted(
            p.name for p in (self.tree / ".repo/local_manifests").iterdir()
        )
        self.assertEqual(manifests, ["linux.xml"])
        manifest = (self.tree / ".repo/local_manifests/linux.xml").read_text(
            encoding="utf-8"
        )
        for path in (
            "packages/apps/PcWayland",
            "packages/apps/PcTerminal",
            "external/zstd",
            "frameworks/base",
        ):
            self.assertIn(f'path="{path}"', manifest)
        product = (self.tree / "vendor/extra/linux/product.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("PcWayland", product)
        self.assertIn("pc-containerd", product)
        self.assertNotIn("libzstd", product)
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("# >>> linux", board)
        self.assertIn("TARGET_KERNEL_CONFIG += container.config", board)
        self.assertIn(
            "SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += "
            "packages/apps/PcTerminal/containerd/sepolicy/private",
            board,
        )
        copy = self.tree / "kernel/k/arch/arm64/configs/container.config"
        self.assertEqual(
            copy.read_text(encoding="utf-8"),
            (ROOT / "modules/linux/overlay/kernel/container.config").read_text(
                encoding="utf-8"
            ),
        )
        code, out, err = self.call_integrate(
            "verify", str(self.tree), "--module", "linux"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_rerun_is_idempotent(self):
        self.assertEqual(
            self.call_integrate("apply", str(self.tree), "--module", "linux")[0], 0
        )
        before = self.tree_bytes()
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "linux")
        self.assertEqual((code, err), (0, ""), err)
        self.assertEqual(before, self.tree_bytes())

    def test_pixel_shift_module_installs_its_files_and_verifies(self):
        args = (str(self.tree), "--module", "pixel-shift")
        code, _, err = self.call_integrate("apply", *args)
        self.assertEqual((code, err), (0, ""), err)
        overlay = ROOT / "modules/pixel-shift/overlay"
        dest = self.tree / "vendor/extra/pixel-shift"
        for source in overlay.rglob("*"):
            if source.is_file():
                copy = dest / source.relative_to(overlay)
                self.assertEqual(copy.read_bytes(), source.read_bytes(), str(copy))
        inherit = (self.tree / "vendor/extra/product.mk").read_text(encoding="utf-8")
        self.assertIn("vendor/extra/pixel-shift/product.mk", inherit)
        self.assertFalse((self.tree / ".repo/local_manifests").exists())
        code, out, err = self.call_integrate("verify", *args)
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)
        (dest / "Android.bp").unlink()
        code, _, err = self.call_integrate("verify", *args)
        self.assertEqual(code, 1)
        self.assertIn("vendor/extra/pixel-shift/Android.bp: missing", err)

    def test_unknown_module_is_refused(self):
        code, _, err = self.call_integrate("apply", str(self.tree), "--module", "nope")
        self.assertEqual(code, 2)
        self.assertIn(
            "no module named nope in the contract "
            "(declared: adaptive-refresh, apps, branding, container-profile, "
            "defaults, dock, filesystems, linux, pc-hid, pc-image, pixel-shift)",
            err,
        )

    def test_real_contract_declares_linux_and_its_manifest_matches(self):
        declared = modules.load(ROOT / "contract/interfaces.json")
        self.assertEqual(
            sorted(declared),
            [
                "adaptive-refresh",
                "apps",
                "branding",
                "container-profile",
                "defaults",
                "dock",
                "filesystems",
                "linux",
                "pc-hid",
                "pc-image",
                "pixel-shift",
            ],
        )
        self.assertEqual(
            declared["linux"]["sources"],
            ["PcWayland", "PcTerminal", "zstd", "frameworks"],
        )
        self.assertEqual(declared["filesystems"]["sources"], ["vold"])
        code, out, err = run_tool(local_manifest, ["--module", "linux", "--check"])
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches the contract", out)
        code, out, err = run_tool(
            local_manifest, ["--module", "filesystems", "--check"]
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches the contract", out)


VOLD_BP = """cc_binary {
    name: "vold",
    init_rc: ["vold.rc"],
}
"""


class RealFilesystemsModuleTest(unittest.TestCase):
    """The real filesystems module installed alone into a fake tree with vold."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.stack = self.tmp / "stack"
        (self.stack / "contract").mkdir(parents=True)
        contract = json.loads(
            (ROOT / "contract/interfaces.json").read_text(encoding="utf-8")
        )
        shutil.copytree(
            ROOT / "modules/filesystems", self.stack / "modules/filesystems"
        )
        shutil.rmtree(self.stack / "modules/filesystems/patches")
        (self.stack / "modules/filesystems/patches").mkdir()
        self.tree = self.tmp / "tree"
        (self.tree / ".repo").mkdir(parents=True)
        device = self.tree / "device/vendor/board"
        device.mkdir(parents=True)
        (device / "BoardConfigCommon.mk").write_text(
            "TARGET_KERNEL_SOURCE := kernel/k\n", encoding="utf-8"
        )
        (self.tree / "kernel/k/arch/arm64/configs").mkdir(parents=True)
        extra = self.tree / "vendor/extra"
        extra.mkdir(parents=True)
        (extra / "product.mk").write_text("# another overlay\n", encoding="utf-8")
        (extra / "BoardConfigExtra.mk").write_text(
            "TARGET_BOOTANIMATION := x\n", encoding="utf-8"
        )
        dest = self.tree / "system/vold"
        dest.mkdir(parents=True)
        (dest / "Android.bp").write_text(VOLD_BP, encoding="utf-8")
        git("init", "-q", ".", cwd=dest)
        git("add", "-A", cwd=dest)
        git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "vold",
            cwd=dest,
        )
        contract["sources"] = {
            "vold": contract["sources"]["vold"]
            | {"commit": git("rev-parse", "HEAD", cwd=dest)},
        }
        contract["modules"] = [
            entry for entry in contract["modules"] if entry["name"] == "filesystems"
        ]
        self.contract_path = self.stack / "contract/interfaces.json"
        self.contract_path.write_text(json.dumps(contract), encoding="utf-8")
        self.out = self.tmp / "out"
        config = self.out / "obj/KERNEL_OBJ/.config"
        config.parent.mkdir(parents=True)
        fragment = ROOT / "modules/filesystems/overlay/kernel/filesystems.config"
        config.write_text(
            "".join(
                f"{option}=y\n"
                for option in integrate.kernel_config.settings(
                    fragment.read_text(encoding="utf-8")
                )
            ),
            encoding="utf-8",
        )

    def call_integrate(self, *args):
        return run_tool(integrate, [*args, "--contract", str(self.contract_path)])

    def tree_bytes(self):
        return {
            p: p.read_bytes()
            for p in self.tree.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }

    def test_apply_installs_fragment_manifest_and_sepolicy_and_verifies(self):
        code, out, err = self.call_integrate(
            "apply", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertNotIn("no app or daemon", err)
        manifest = (self.tree / ".repo/local_manifests/filesystems.xml").read_text(
            encoding="utf-8"
        )
        self.assertIn('path="system/vold"', manifest)
        copy = self.tree / "kernel/k/arch/arm64/configs/filesystems.config"
        self.assertEqual(
            copy.read_text(encoding="utf-8"),
            (ROOT / "modules/filesystems/overlay/kernel/filesystems.config").read_text(
                encoding="utf-8"
            ),
        )
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn("# >>> filesystems", board)
        self.assertIn("TARGET_KERNEL_CONFIG += filesystems.config", board)
        self.assertIn(
            "SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += vendor/extra/filesystems/sepolicy",
            board,
        )
        sep = self.tree / "vendor/extra/filesystems/sepolicy"
        self.assertEqual(
            (sep / "filesystems_ntfs3.te").read_text(encoding="utf-8"),
            (
                ROOT / "modules/filesystems/overlay/sepolicy/filesystems_ntfs3.te"
            ).read_text(encoding="utf-8"),
        )
        self.assertIn(
            "genfscon ntfs3 / u:object_r:filesystems_ntfs3:s0",
            (sep / "genfs_contexts").read_text(encoding="utf-8"),
        )
        self.assertFalse((self.tree / "vendor/extra/filesystems/product.mk").exists())
        self.assertEqual(
            (self.tree / "vendor/extra/product.mk").read_text(encoding="utf-8"),
            "# another overlay\n",
        )
        code, out, err = self.call_integrate(
            "verify", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_rerun_is_idempotent(self):
        self.assertEqual(
            self.call_integrate("apply", str(self.tree), "--module", "filesystems")[0],
            0,
        )
        before = self.tree_bytes()
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertEqual(before, self.tree_bytes())

    def test_a_sepolicy_subdirectory_is_refused(self):
        self.stack_mkdir = self.stack / "modules/filesystems/overlay/sepolicy/stray"
        self.stack_mkdir.mkdir(parents=True)
        (self.stack_mkdir / "stray.te").write_text("x\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual(code, 2)
        self.assertIn("a sepolicy subdirectory is not installed", err)
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual(code, 1)
        self.assertIn("a sepolicy subdirectory of module filesystems", err)

    def test_the_vendor_subdirectory_installs_and_applies(self):
        self.stack_mkdir = self.stack / "modules/filesystems/overlay/sepolicy/vendor"
        self.stack_mkdir.mkdir(parents=True)
        (self.stack_mkdir / "files.te").write_text("x\n", encoding="utf-8")
        (self.stack_mkdir / "public").mkdir()
        (self.stack_mkdir / "public" / "types.te").write_text("y\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "apply", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertTrue(
            (self.tree / "vendor/extra/filesystems/sepolicy/vendor/files.te").is_file()
        )
        self.assertTrue(
            (
                self.tree / "vendor/extra/filesystems/sepolicy/vendor/public/types.te"
            ).is_file()
        )
        board = (self.tree / "vendor/extra/BoardConfigExtra.mk").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "BOARD_VENDOR_SEPOLICY_DIRS += vendor/extra/filesystems/sepolicy/vendor",
            board,
        )
        code, out, err = self.call_integrate(
            "verify", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)

    def test_verify_reports_a_changed_sepolicy_file(self):
        self.call_integrate("apply", str(self.tree), "--module", "filesystems")
        changed = self.tree / "vendor/extra/filesystems/sepolicy/filesystems_ntfs3.te"
        changed.write_text("# changed\n", encoding="utf-8")
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual(code, 1)
        self.assertIn("not the sepolicy file of this module", err)

    def test_verify_reports_a_missing_sepolicy_file(self):
        self.call_integrate("apply", str(self.tree), "--module", "filesystems")
        (self.tree / "vendor/extra/filesystems/sepolicy/genfs_contexts").unlink()
        code, _, err = self.call_integrate(
            "verify", str(self.tree), "--module", "filesystems"
        )
        self.assertEqual(code, 1)
        self.assertIn("vendor/extra/filesystems/sepolicy/genfs_contexts: missing", err)

    def test_check_output_passes_with_the_fragment_options(self):
        code, out, err = self.call_integrate(
            "check-output",
            str(self.out),
            "--tree",
            str(self.tree),
            "--module",
            "filesystems",
        )
        self.assertEqual((code, err), (0, ""), err)
        self.assertIn("matches this repository", out)
