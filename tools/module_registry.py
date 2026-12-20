#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The extension modules declared by contract/interfaces.json.

A module is one self-contained extension under modules/<name>/: the local
manifest fragment of its projects, its patch sets (patches/<source>/*.patch),
its overlay files (overlay/...), its tests and its README. The contract declares
every module with its name, description, sources, patches directory and files,
so the integration tools never hard-code a module.

  modules.py check [--contract FILE]

Paths of a declaration are relative to the repository root: the parent of the
contract/ directory holding the contract, or the contract's own directory when
it does not sit in contract/.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import projects

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract/interfaces.json"
DEFAULT = "linux"
REQUIRED = ("name", "description", "sources", "patches", "files")
# A module with no sources (an asset module: nothing pinned, nothing
# device-specific, the caller's options make its files) declares the entry
# with no patch set at all.
ASSET = ("name", "description", "sources", "files")
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")


class ModuleError(Exception):
    """The modules declaration of the contract cannot be used."""


def contract_root(contract_path):
    """The repository root the module paths of a contract are relative to."""
    path = Path(contract_path).resolve()
    if path.parent.name == "contract":
        return path.parent.parent
    return path.parent


def safe(value, where):
    """The relative path value, refused when it is not a safe relative path."""
    if not projects.safe_path(value):
        raise ModuleError(
            f"{where}: {value!r} is not a relative path inside the repository"
        )
    return value


def source_list(entry, where, sources):
    """The module's sources: known contract sources, each named once, possibly none.

    A module may carry no source at all: an asset module installs the files its
    caller gives it and nothing of the contract, so it declares no pinned
    project and no patch set.
    """
    names = entry.get("sources")
    if not isinstance(names, list):
        raise ModuleError(
            f"{where}: no sources: the module must declare a sources list"
        )
    seen = set()
    for name in names:
        if not isinstance(name, str) or name not in sources:
            raise ModuleError(f"{where}: unknown source {name!r}")
        if name in seen:
            raise ModuleError(f"{where}: source {name} is listed twice")
        seen.add(name)
    return list(names)


def validate(contract, root, where):
    """{name: module} of a contract, every declaration and path checked."""
    if not isinstance(contract, dict) or not isinstance(contract.get("sources"), dict):
        raise ModuleError(f"{where}: the contract has no sources")
    declared = contract.get("modules")
    if not isinstance(declared, list) or not declared:
        raise ModuleError(f"{where}: modules must be a non-empty list")
    modules = {}
    for entry in declared:
        if not isinstance(entry, dict):
            raise ModuleError(f"{where}: a module is not an object")
        keys = set(entry)
        if keys != set(REQUIRED) and keys != set(ASSET):
            raise ModuleError(
                f"{where}: a module must declare exactly {', '.join(REQUIRED)}"
                f" and, with no sources, {', '.join(ASSET)}"
            )
        name = entry["name"]
        if not isinstance(name, str) or not NAME.match(name):
            raise ModuleError(
                f"{where}: module name {name!r} is not [A-Za-z][A-Za-z0-9_.-]*"
            )
        if name in modules:
            raise ModuleError(f"{where}: module {name} is declared twice")
        here = f"{where}: module {name}"
        if (
            not isinstance(entry["description"], str)
            or not entry["description"].strip()
        ):
            raise ModuleError(f"{here}: description must be a non-empty string")
        module_dir = f"modules/{name}"
        sources = source_list(entry, here, contract["sources"])
        patches_path = None
        if not sources:
            if "patches" in entry:
                raise ModuleError(
                    f"{here}: a module with no sources declares no patch set"
                )
        else:
            if "patches" not in entry:
                raise ModuleError(
                    f"{here}: a module with sources declares no patch set: "
                    f"patches must be {module_dir}/patches"
                )
            patches = safe(entry["patches"], here)
            if patches != f"{module_dir}/patches":
                raise ModuleError(f"{here}: patches must be {module_dir}/patches")
            patches_path = root / patches
            if not patches_path.is_dir():
                raise ModuleError(f"{here}: patch directory {patches_path} is missing")
            for child in sorted(patches_path.iterdir()):
                if child.is_dir() and child.name not in sources:
                    raise ModuleError(
                        f"{here}: patch set {child.name} is not a source of the module"
                    )
        files = entry["files"]
        if not isinstance(files, list):
            raise ModuleError(f"{here}: files must be a list")
        paths, fragments, seen_files = [], [], set()
        for value in files:
            relative = safe(value, here)
            path = root / relative
            if not relative.startswith(module_dir + "/"):
                raise ModuleError(f"{here}: file {relative} is outside {module_dir}")
            if relative in seen_files:
                raise ModuleError(f"{here}: file {relative} is listed twice")
            seen_files.add(relative)
            if not path.is_file():
                raise ModuleError(f"{here}: file {path} is missing")
            if relative.startswith(f"{module_dir}/overlay/kernel/"):
                fragments.append(path)
            paths.append(path)
        if len(fragments) > 1:
            raise ModuleError(
                f"{here}: {len(fragments)} kernel fragments, at most one expected"
            )
        declared = {
            "name": name,
            "description": entry["description"],
            "sources": sources,
            "files": paths,
        }
        if patches_path is not None:
            declared["patches"] = patches_path
        modules[name] = declared
    return modules


def load(contract_path):
    """{name: module} of the contract; {} when the contract declares no modules."""
    path = Path(contract_path)
    try:
        contract = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ModuleError(f"{contract_path}: {error}") from error
    if "modules" not in contract:
        return {}
    return validate(contract, contract_root(path), str(contract_path))


def get(declared, name):
    """The module named name, refused when the contract does not declare it."""
    if name not in declared:
        names = ", ".join(sorted(declared)) or "none"
        raise ModuleError(f"no module named {name} in the contract (declared: {names})")
    return declared[name]


def kernel_fragment(module):
    """The kernel configuration fragment of the module, or None."""
    for path in module["files"]:
        if path.parent.name == "kernel" and path.parent.parent.name == "overlay":
            return path
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contract", default=str(CONTRACT))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    args = parser.parse_args(argv)
    try:
        declared = load(args.contract)
        if not declared:
            raise ModuleError(f"{args.contract}: no modules declared")
    except ModuleError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(f"check: {len(declared)} module(s): {', '.join(sorted(declared))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
