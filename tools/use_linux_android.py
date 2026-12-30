#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Add modules of the contract to a LineageOS tree a caller already synced.

Run by the composite action .github/actions/linux-android and by the reusable
workflow .github/workflows/integrate.yml. The tree keeps the caller's own
device manifest: this only adds .repo/local_manifests/<module>.xml of each
module to .repo/local_manifests.

  1. Restore earlier patches of the chosen sources when every source path is
     already checked out (patchset.py restore), so the sync never meets a
     modified worktree.
  2. Write the local manifest of every module (local_manifest.py).
  3. repo sync the projects of those manifests (--no-sync skips it).
  4. integrate.py apply --module, then verify --module, per module
     (--no-verify skips the check), so only the modules' files, patches and
     manifests are installed; the modules that carry a platform-patches
     directory apply first, their sets being the base layer of system/sepolicy
     (a module tool that patches the policy itself stacks on them).

The modules come from the contract: --modules holds a space list and empty
picks every declared module; --manifest-only stops after the manifests, the
shape the shared action exposes; --module keeps the one-module form, with
--sources restricting it, or naming the sources of a contract without
modules. The tools run directly on the runner (--engine host, the default:
the runner or the caller's job container), or inside a container of the
caller's engine (podman or docker) built from --image; the tree and the
stack are mounted at /tree and /stack, and the host's repo script is mounted
into the container for the sync.

  use_linux_android.py --tree DIR --stack DIR [--modules "M1 M2"]
      [--manifest-only] [--module NAME] [--sources "A B C"] [--option KEY=VALUE]
      [--bootanimation FILE] [--recovery-images DIR] [--recovery-colors COLOURS]
      [--apps JSON] [--engine host|podman|docker] [--image IMAGE]
      [--no-sync] [--no-verify]
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import module_registry as modules

DEFAULT_IMAGE = "python:3.12"
ENGINES = ("host", "podman", "docker")
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
SYNC_ARGS = [
    "sync",
    "-c",
    "--no-clone-bundle",
    "--no-tags",
    "--optimized-fetch",
    "--fail-fast",
    "--retry-fetches=3",
    "--force-sync",
    "-j4",
]


class StackError(Exception):
    """The tree, the stack or the engine cannot be used."""


def source_names(text):
    """The split source list, validated as contract source names."""
    names = text.split()
    if not names:
        raise StackError("the sources list is empty")
    bad = [name for name in names if not NAME.match(name)]
    if bad:
        raise StackError(f"bad source name: {', '.join(bad)}")
    return names


def contract_paths(stack, names):
    """The tree paths of the chosen sources, read from the stack's contract."""
    contract_file = Path(stack) / "contract/interfaces.json"
    try:
        with open(contract_file, encoding="utf-8") as handle:
            sources = json.load(handle)["sources"]
    except (OSError, ValueError, KeyError) as error:
        raise StackError(f"{contract_file}: {error}") from error
    paths = []
    for name in names:
        entry = sources.get(name) if isinstance(sources, dict) else None
        if not isinstance(entry, dict) or not entry.get("path"):
            raise StackError(
                f"{contract_file}: no source named {name} with a tree path"
            )
        paths.append(entry["path"])
    return paths


def selection(stack, module, sources):
    """(source names, module patches directory or None, module named) for a
    run; a module without sources carries no patch directory."""
    if not NAME.match(module):
        raise StackError(f"bad module name: {module}")
    contract_file = Path(stack) / "contract/interfaces.json"
    try:
        declared = modules.load(contract_file)
    except modules.ModuleError as error:
        raise StackError(str(error)) from error
    if not declared:
        if not sources or not sources.strip():
            raise StackError(
                f"{contract_file}: the contract declares no modules; pass --sources"
            )
        return source_names(sources), None, False
    try:
        chosen = modules.get(declared, module)
    except modules.ModuleError as error:
        raise StackError(str(error)) from error
    if sources and sources.strip():
        if not chosen["sources"]:
            raise StackError(f"module {module} has no sources: drop --sources")
        return source_names(sources), chosen.get("patches"), True
    return list(chosen["sources"]), chosen.get("patches"), True


def plan_modules(stack, module, sources, modules_text=None):
    """The integration plan: one entry per module, each
    (module name, patches directory or None, module named, and whether the
    module takes the apps declaration).

    A --modules run holds one entry per module, and empty picks every
    declared module; a --module run (the default) holds one entry, named
    when the contract declares modules, carrying the --sources list when the
    contract has none. Raises StackError when --sources meets --modules or
    a module list the contract does not declare.
    """
    if modules_text is None:
        names, patches, named = selection(stack, module, sources)
        takes_apps = False
        if named:
            declared = modules.load(Path(stack) / "contract/interfaces.json")
            takes_apps = bool(declared[module].get("generator"))
        return [(module, patches, names, named, takes_apps)]
    if sources and sources.strip():
        raise StackError("--sources restricts one module: drop it for --modules")
    contract_file = Path(stack) / "contract/interfaces.json"
    try:
        declared = modules.load(contract_file)
    except modules.ModuleError as error:
        raise StackError(str(error)) from error
    if not declared:
        raise StackError(f"{contract_file}: the contract declares no module")
    names = modules_text.split()
    for name in names:
        try:
            modules.get(declared, name)
        except modules.ModuleError as error:
            raise StackError(str(error)) from error
    return [
        (
            name,
            declared[name].get("patches"),
            list(declared[name]["sources"]),
            True,
            bool(declared[name].get("generator")),
        )
        for name in (names or sorted(declared))
    ]


class Runner:
    """Runs one tool either on the host or inside a podman/docker container."""

    def __init__(self, engine, image, tree, stack, assets=()):
        self.engine = engine
        self.image = image
        self.tree = tree.resolve()
        self.stack = stack.resolve()
        # The files and directories of the caller's options, outside both.
        self.assets = [Path(asset).resolve() for asset in assets]

    def translate(self, token):
        """Map a host path of the tree, the stack or an asset to its container path."""
        if token in [str(asset) for asset in self.assets]:
            return f"/assets/{[str(asset) for asset in self.assets].index(token)}"
        if token == str(self.tree) or token.startswith(f"{self.tree}{os.sep}"):
            return "/tree" + token[len(str(self.tree)) :]
        if token == str(self.stack) or token.startswith(f"{self.stack}{os.sep}"):
            return "/stack" + token[len(str(self.stack)) :]
        return token

    def command(self, args, cwd=None, needs_repo=False, token=False):
        """The argv to run args (host paths) with working directory cwd.

        token forwards the caller's GITHUB_TOKEN into the container, by name
        only: the value never appears on a command line (audit L61 4.3)."""
        if self.engine == "host":
            return args, str(cwd) if cwd else None
        if self.engine == "podman":
            user = ["--userns=keep-id"]
        else:
            user = ["--user", f"{os.getuid()}:{os.getgid()}"]
        # Forwarded by name only, and only by the sync: the pinned apply and
        # verify of the stack are run without the caller's token.
        if token and os.environ.get("GITHUB_TOKEN"):
            user += ["-e", "GITHUB_TOKEN"]
        mounts = [
            "-v",
            f"{self.tree}:/tree",
            "-v",
            f"{self.stack}:/stack:ro",
        ]
        for index, asset in enumerate(self.assets):
            mounts += ["-v", f"{asset}:/assets/{index}:ro"]
        if needs_repo:
            repo = shutil.which("repo")
            if not repo:
                raise StackError(
                    f"engine {self.engine} needs repo on the host to run the sync: "
                    "install repo or pass --no-sync"
                )
            mounts += ["-v", f"{repo}:/usr/local/bin/repo:ro"]
        if cwd is not None:
            where = self.translate(str(Path(cwd).resolve()))
        else:
            where = "/stack"
        argv = [
            self.engine,
            "run",
            "--rm",
            "--init",
            *user,
            "--security-opt",
            "label=disable",
            *mounts,
            "-e",
            "HOME=/tmp",
            "-w",
            where,
            self.image,
            *[self.translate(token) for token in args],
        ]
        return argv, None

    def run(self, args, cwd=None, needs_repo=False, token=False):
        """Run args; a non-zero exit stops with the command that failed.

        Only the repo sync keeps the caller's GITHUB_TOKEN: the pinned tools
        of the stack are run without it (audit L61 4.3)."""
        argv, where = self.command(args, cwd, needs_repo, token)
        env = None
        if self.engine == "host" and not token and os.environ.get("GITHUB_TOKEN"):
            env = dict(os.environ)
            del env["GITHUB_TOKEN"]
        try:
            done = subprocess.run(
                argv, cwd=where, check=False, capture_output=False, env=env
            )
        except OSError as error:
            raise StackError(f"{argv[0]}: {error}") from error
        if done.returncode != 0:
            shown = " ".join(str(token) for token in argv)
            raise StackError(f"{shown}: exit {done.returncode}")


def asset_path(text):
    """The absolute path of a caller's asset option, which must exist."""
    path = Path(text).resolve()
    if not path.exists():
        raise StackError(f"{text}: no such file or directory")
    return str(path)


def stack_dir(stack):
    """Validate the lineage-linux checkout that holds the tools."""
    stack = Path(stack).resolve()
    for relative in (
        "tools/integrate.py",
        "tools/local_manifest.py",
        "tools/patchset.py",
    ):
        if not (stack / relative).is_file():
            raise StackError(f"{stack}: {relative} is missing")
    return stack


def run(
    tree,
    stack,
    sources=None,
    module=modules.DEFAULT,
    engine="host",
    image=DEFAULT_IMAGE,
    sync=True,
    verify=True,
    python=None,
    options=None,
    apps="",
    out=print,
    bootanimation="",
    recovery_images="",
    recovery_colors="",
    diagnostics="",
    modules_text=None,
    manifest_only=False,
):
    tree = Path(tree).resolve()
    stack = stack_dir(stack)
    engine = engine.lower()
    if engine not in ENGINES:
        raise StackError(f"engine must be one of {', '.join(ENGINES)}: {engine}")
    if not (tree / ".repo").is_dir():
        raise StackError(f"{tree}: not a synced LineageOS tree (no .repo)")
    plan = plan_modules(stack, module, sources or "", modules_text)
    all_names = [name for _, _, names, _, _ in plan for name in names]
    paths = contract_paths(stack, all_names)
    py = python or sys.executable
    bootanimation = asset_path(bootanimation) if bootanimation else ""
    recovery_images = asset_path(recovery_images) if recovery_images else ""
    diagnostics = asset_path(diagnostics) if diagnostics else ""
    assets = [path for path in (bootanimation, recovery_images, diagnostics) if path]
    if assets and len(plan) != 1:
        raise StackError(
            "the caller's assets apply to one module: pass one module name"
        )
    runner = Runner(engine, image, tree, stack, assets)
    # The platform patches of a previous run come off before any sync (the
    # caller of --manifest-only syncs after this too).
    runner.run(
        [
            py,
            str(stack / "tools/platform_patches.py"),
            "restore",
            str(tree),
        ]
    )
    picked = ", ".join(name for name, _, _, _, _ in plan)
    present = all(
        (tree / path).exists() and (tree / path / ".git").exists() for path in paths
    )
    for name, patches, names, named, _ in plan:
        patch_dirs = [patches] if patches is not None else [stack / "patches"]
        with_patches = [
            source
            for source in names
            if any(
                patch.is_file()
                for d in patch_dirs
                for patch in sorted((d / source).glob("*.patch"))
            )
        ]
        if present and with_patches:
            restore_args = [
                py,
                str(stack / "tools/patchset.py"),
                "restore",
                "--tree",
                str(tree),
                "--any-revision",
            ]
            for source in with_patches:
                restore_args += ["--source", source]
            runner.run(restore_args)
        choose = ["--module", name] if named else []
        if not named:
            for source in names:
                choose += ["--source", source]
        runner.run(
            [
                py,
                str(stack / "tools/local_manifest.py"),
                *choose,
                "--output",
                str(tree / f".repo/local_manifests/{name}.xml"),
            ]
        )
    # The neverallow patch of the apps module rides on the tree's
    # system/sepolicy checkout: take it off before a sync, the way the patch
    # sets above are taken off. A module without it answers nothing to do.
    runner.run(
        [
            py,
            str(stack / "tools/apps_module.py"),
            "sepolicy-restore",
            "--tree",
            str(tree),
        ]
    )
    if manifest_only:
        # The manifest prep of the shared action: the caller syncs and applies.
        out(
            f"use_linux_android: {tree}: {picked}: "
            f"{', '.join(all_names) or 'no source'}"
        )
        return
    if sync and paths:
        runner.run(["repo", *SYNC_ARGS, *paths], cwd=tree, needs_repo=True, token=True)
    asset_args = []
    if bootanimation:
        asset_args += ["--bootanimation", bootanimation]
    if recovery_images:
        asset_args += ["--recovery-images", recovery_images]
    if recovery_colors:
        asset_args += ["--recovery-colors", recovery_colors]
    if diagnostics:
        asset_args += ["--diagnostics", diagnostics]
    option_args = [
        argument
        for key, value in (options or {}).items()
        for argument in ("--option", f"{key}={value}")
    ]
    # The sets of platform policy are the base layer of system/sepolicy: the
    # modules that carry one apply their tooling first (a module tool that
    # patches the policy itself, like the apps module's neverallow patch,
    # stacks on top of the sets, and platform_patches refuses a set whose
    # files carry a modification no set explains). The caller's order stands
    # inside each half, and the verify order stays the caller's.
    base = [
        entry
        for entry in plan
        if (stack / "modules" / entry[0] / "platform-patches").is_dir()
    ]
    for name, _, sources_of, named, takes_apps in base + [
        entry for entry in plan if entry not in base
    ]:
        choose = ["--module", name] if named else []
        if not named:
            for source in sources_of:
                choose += ["--source", source]
        runner.run(
            [
                py,
                str(stack / "tools/integrate.py"),
                "apply",
                str(tree),
                *choose,
                *option_args,
                *asset_args,
                *(["--apps", apps] if apps and takes_apps else []),
            ]
        )
    if verify:
        for name, _, sources_of, named, _ in plan:
            choose = ["--module", name] if named else []
            if not named:
                for source in sources_of:
                    choose += ["--source", source]
            runner.run(
                [
                    py,
                    str(stack / "tools/integrate.py"),
                    "verify",
                    str(tree),
                    *choose,
                    *option_args,
                    *asset_args,
                ]
            )
    out(f"use_linux_android: {tree}: {picked}: {', '.join(all_names) or 'no source'}")


def option_values(pairs):
    """{key: value} of the --option arguments: KEY=VALUE, keys unique."""
    options = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key or not value or value != value.strip():
            raise StackError(f"--option {pair!r}: use KEY=VALUE")
        if key in options:
            raise StackError(f"--option {pair!r}: {key} is given twice")
        options[key] = value
    return options


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", default=os.environ.get("LINUX_ANDROID_TREE", ""))
    parser.add_argument("--stack", default=os.environ.get("LINUX_ANDROID_STACK", ""))
    parser.add_argument(
        "--module", default=os.environ.get("LINUX_ANDROID_MODULE", modules.DEFAULT)
    )
    parser.add_argument(
        "--modules",
        default=os.environ.get("LINUX_ANDROID_MODULES"),
        help="space list of modules (empty: every declared module)",
    )
    parser.add_argument(
        "--manifest-only",
        action="store_true",
        help="write the local manifests of the modules only, then stop",
    )
    parser.add_argument(
        "--sources", default=os.environ.get("LINUX_ANDROID_SOURCES", "")
    )
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="value for one option of the module (repeatable)",
    )
    parser.add_argument(
        "--apps", default=os.environ.get("LINUX_ANDROID_APPS", "").strip()
    )
    parser.add_argument(
        "--engine", default=os.environ.get("LINUX_ANDROID_ENGINE", "host")
    )
    parser.add_argument(
        "--image", default=os.environ.get("LINUX_ANDROID_IMAGE", DEFAULT_IMAGE)
    )
    parser.add_argument(
        "--bootanimation", default=os.environ.get("LINUX_ANDROID_BOOTANIMATION", "")
    )
    parser.add_argument(
        "--recovery-images",
        default=os.environ.get("LINUX_ANDROID_RECOVERY_IMAGES", ""),
        dest="recovery_images",
    )
    parser.add_argument(
        "--recovery-colors",
        default=os.environ.get("LINUX_ANDROID_RECOVERY_COLORS", ""),
        dest="recovery_colors",
    )
    parser.add_argument(
        "--diagnostics", default=os.environ.get("LINUX_ANDROID_DIAGNOSTICS", "")
    )
    parser.add_argument("--no-sync", action="store_true")
    parser.add_argument("--no-verify", action="store_true")
    args = parser.parse_args(argv)
    if not args.tree or not args.stack:
        print("error: --tree and --stack are required", file=sys.stderr)
        return 2
    try:
        pairs = args.option
        if not pairs and os.environ.get("LINUX_ANDROID_OPTIONS", "").strip():
            pairs = re.split(r"[,\s]+", os.environ["LINUX_ANDROID_OPTIONS"].strip())
        run(
            args.tree,
            args.stack,
            args.sources,
            module=args.module,
            modules_text=args.modules,
            manifest_only=args.manifest_only,
            engine=args.engine,
            image=args.image,
            sync=not args.no_sync,
            verify=not args.no_verify,
            bootanimation=args.bootanimation,
            recovery_images=args.recovery_images,
            recovery_colors=args.recovery_colors,
            diagnostics=args.diagnostics,
            options=option_values(pairs),
            apps=args.apps,
        )
    except StackError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
