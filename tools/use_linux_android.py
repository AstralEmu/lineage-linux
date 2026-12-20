#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Add a module of the contract to a LineageOS tree a caller already synced.

Run by the composite action .github/actions/linux-android and by the reusable
workflow .github/workflows/integrate.yml. The tree keeps the caller's own
device manifest: this only adds .repo/local_manifests/<module>.xml to
.repo/local_manifests.

  1. Restore earlier patches of the chosen sources when every source path is
     already checked out (patchset.py restore), so the sync never meets a
     modified worktree.
  2. Write the local manifest of the chosen sources (local_manifest.py).
  3. repo sync the projects of that manifest (--no-sync skips it).
  4. integrate.py apply --module, then verify --module (--no-verify skips the
     check), so only that module's files, patches and manifest are installed.

The module comes from the contract (default: linux); --sources restricts the
module, or names the sources of a contract without modules. The tools run
directly on the runner (--engine host, the default: the runner or the caller's
job container), or inside a container of the caller's engine (podman or docker)
built from --image; the tree and the stack are mounted at /tree and /stack, and
the host's repo script is mounted into the container for the sync.

  use_linux_android.py --tree DIR --stack DIR [--module NAME] [--sources "A B C"]
      [--option KEY=VALUE] [--apps JSON] [--engine host|podman|docker] [--image IMAGE]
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


class Runner:
    """Runs one tool either on the host or inside a podman/docker container."""

    def __init__(self, engine, image, tree, stack):
        self.engine = engine
        self.image = image
        self.tree = tree.resolve()
        self.stack = stack.resolve()

    def translate(self, token):
        """Map a host path of the tree or the stack to its container path."""
        if token == str(self.tree) or token.startswith(f"{self.tree}{os.sep}"):
            return "/tree" + token[len(str(self.tree)) :]
        if token == str(self.stack) or token.startswith(f"{self.stack}{os.sep}"):
            return "/stack" + token[len(str(self.stack)) :]
        return token

    def command(self, args, cwd=None, needs_repo=False):
        """The argv to run args (host paths) with working directory cwd."""
        if self.engine == "host":
            return args, str(cwd) if cwd else None
        if self.engine == "podman":
            user = ["--userns=keep-id"]
        else:
            user = ["--user", f"{os.getuid()}:{os.getgid()}"]
        # Forwarded by name only: the value never appears on a command line.
        if os.environ.get("GITHUB_TOKEN"):
            user += ["-e", "GITHUB_TOKEN"]
        mounts = [
            "-v",
            f"{self.tree}:/tree",
            "-v",
            f"{self.stack}:/stack:ro",
        ]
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

    def run(self, args, cwd=None, needs_repo=False):
        """Run args; a non-zero exit stops with the command that failed."""
        argv, where = self.command(args, cwd, needs_repo)
        try:
            done = subprocess.run(argv, cwd=where, check=False, capture_output=False)
        except OSError as error:
            raise StackError(f"{argv[0]}: {error}") from error
        if done.returncode != 0:
            shown = " ".join(str(token) for token in argv)
            raise StackError(f"{shown}: exit {done.returncode}")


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
):
    tree = Path(tree).resolve()
    stack = stack_dir(stack)
    engine = engine.lower()
    if engine not in ENGINES:
        raise StackError(f"engine must be one of {', '.join(ENGINES)}: {engine}")
    if not (tree / ".repo").is_dir():
        raise StackError(f"{tree}: not a synced LineageOS tree (no .repo)")
    names, patches, named = selection(stack, module, sources or "")
    paths = contract_paths(stack, names)
    py = python or sys.executable
    runner = Runner(engine, image, tree, stack)
    source_args = []
    for name in names:
        source_args += ["--source", name]
    option_args = [
        argument
        for key, value in (options or {}).items()
        for argument in ("--option", f"{key}={value}")
    ]
    if named:
        choose = ["--module", module]
    else:
        choose = source_args

    present = all(
        (tree / path).exists() and (tree / path / ".git").exists() for path in paths
    )
    patch_dirs = [patches] if patches is not None else [stack / "patches"]
    with_patches = [
        name for name in names if any((d / name).is_dir() for d in patch_dirs)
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
        for name in with_patches:
            restore_args += ["--source", name]
        runner.run(restore_args)

    runner.run(
        [
            py,
            str(stack / "tools/local_manifest.py"),
            *choose,
            "--output",
            str(tree / f".repo/local_manifests/{module}.xml"),
        ]
    )
    if sync and paths:
        runner.run(["repo", *SYNC_ARGS, *paths], cwd=tree, needs_repo=True)
    runner.run(
        [
            py,
            str(stack / "tools/integrate.py"),
            "apply",
            str(tree),
            *choose,
            *option_args,
            *(["--apps", apps] if apps else []),
        ]
    )
    if verify:
        runner.run(
            [
                py,
                str(stack / "tools/integrate.py"),
                "verify",
                str(tree),
                *choose,
                *option_args,
            ]
        )
    out(f"use_linux_android: {tree}: {module}: {', '.join(names) or 'no source'}")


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
            engine=args.engine,
            image=args.image,
            sync=not args.no_sync,
            verify=not args.no_verify,
            options=option_values(pairs),
            apps=args.apps,
        )
    except StackError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
