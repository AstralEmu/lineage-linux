#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The extension modules declared by contract/interfaces.json.

A module is one self-contained extension under modules/<name>/: the local
manifest fragment of its projects, its patch sets (patches/<source>/*.patch),
its overlay files (overlay/...), its tests and its README. The contract declares
every module with its name, description, sources, patches directory and files,
so the integration tools never hard-code a module.

A module without sources (nothing pinned, no patch set) declares [] once: the
contract gives it no "patches" key, its tree files sit under
modules/<name>/overlay/ (installed to vendor/extra/<name>/), and it may carry
"options": {key: {description, default}} that a caller fills with
tools/integrate.py --option; tools/integrate.py renders them into the tree.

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
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
OPTION = re.compile(r"^[a-z][a-z0-9_]*$")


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


def validated_options(entry, here):
    """The options of a module, refused when anything is off, None when absent."""
    options = entry.get("options")
    if options is None:
        return None
    if not isinstance(options, dict) or not options:
        raise ModuleError(f"{here}: options must be a non-empty object")
    for key, option in options.items():
        if not OPTION.match(key):
            raise ModuleError(f"{here}: option {key!r} is not [a-z][a-z0-9_]*")
        if not isinstance(option, dict) or set(option) != {"description", "default"}:
            raise ModuleError(
                f"{here}: option {key} must declare exactly description, default"
            )
        if (
            not isinstance(option["description"], str)
            or not option["description"].strip()
        ):
            raise ModuleError(
                f"{here}: option {key}: description must be a non-empty string"
            )
        value = option["default"]
        if not isinstance(value, str) or value != value.strip() or "\n" in value:
            raise ModuleError(
                f"{here}: option {key}: default must be a single-line "
                "string (empty: the caller sets the value)"
            )
    return options


def source_list(entry, where, sources):
    """The module's sources: known contract sources, each named once. A module
    without sources (tree files and options only: no pin, no patch set)
    declares []; validate() refuses a patches directory for it."""
    names = entry.get("sources")
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ModuleError(f"{where}: sources must be a list of source names")
    if not names:
        return []
    seen = set()
    for name in names:
        if name not in sources:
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
        sources = entry.get("sources")
        plain = isinstance(sources, list) and sources == []
        if plain and "patches" in entry:
            raise ModuleError(f"{where}: a module without sources declares no patches")
        required = set(REQUIRED) - ({"patches"} if plain else set())
        tolerated = {"options", "generator"} if plain else {"options"}
        if set(entry) - required - tolerated or required - set(entry):
            raise ModuleError(
                f"{where}: a module must declare exactly {', '.join(sorted(required))}"
                + (" (and at most options, generator)" if plain else "")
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
        if sources:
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
        fragment = fragments[0] if fragments else None
        if sources:
            modules[name] = {
                "name": name,
                "description": entry["description"],
                "sources": sources,
                "patches": patches_path,
                "files": paths,
                "kernel": fragment,
            }
            options = validated_options(entry, here)
            if options is not None:
                modules[name]["options"] = options
            continue
        options = validated_options(entry, here)
        base = root / module_dir / "overlay"
        modules[name] = {
            "name": name,
            "description": entry["description"],
            "sources": [],
            "files": paths,
            "kernel": fragment,
            "overlay": [
                (path, path.relative_to(base).as_posix())
                for path in paths
                if base in path.parents and path.relative_to(base).parts[0] != "kernel"
            ],
        }
        if options is not None:
            modules[name]["options"] = options
        if "generator" in entry:
            allowed = entry["generator"] == "pc-image" or (
                entry["generator"] == "apps" and "abi" in (options or {})
            )
            if not allowed:
                raise ModuleError(
                    f"{here}: the only generators are apps with an abi option and pc-image"
                )
            modules[name]["generator"] = entry["generator"]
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
    return module["kernel"]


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
