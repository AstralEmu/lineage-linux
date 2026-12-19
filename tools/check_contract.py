#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check contract/interfaces.json against the sources it describes.

Every value of the contract is declared once and must be found in each file that
uses it. A missing source, file or match is a failure: nothing is skipped.

  check_contract.py upstream --cache DIR   pinned upstream repositories (cloned into DIR)
  check_contract.py tree --tree DIR        a synced LineageOS tree
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
TREE = "tree"


class ContractError(Exception):
    """The contract or a pinned checkout is unusable."""


def load(path):
    try:
        contract = json.loads(Path(path).read_text(encoding="utf-8"))
        for key in ("sources", "interfaces", "porting", "tree"):
            contract[key]
    except (OSError, ValueError, KeyError) as error:
        raise ContractError(f"{path}: {error!r}") from error
    for interface in contract["interfaces"]:
        used = set()
        for item in interface["evidence"]:
            if item["source"] != TREE and item["source"] not in contract["sources"]:
                raise ContractError(
                    f"{interface['id']}: unknown source {item['source']}"
                )
            used.update(PLACEHOLDER.findall(item["pattern"]))
        declared = set(interface["values"])
        if used != declared:
            raise ContractError(
                f"{interface['id']}: values never proven {sorted(declared - used)}, "
                f"undeclared {sorted(used - declared)}"
            )
    return contract


def expand(pattern, values):
    return PLACEHOLDER.sub(
        lambda match: re.escape(str(values[match.group(1)])), pattern
    )


def checks(contract, mode):
    """Yield (id, source, file, regex or None, expected presence)."""

    def wanted(source):
        return (source == TREE) == (mode == TREE)

    for interface in contract["interfaces"]:
        for item in interface["evidence"]:
            if wanted(item["source"]):
                yield (
                    interface["id"],
                    item["source"],
                    item["file"],
                    expand(item["pattern"], interface["values"]),
                    True,
                )
    for item in contract["porting"]:
        if wanted(item["source"]):
            yield item["id"], item["source"], item["file"], item["pattern"], True
    if mode == TREE:
        for item in contract["tree"]:
            yield (
                item["id"],
                TREE,
                item["file"],
                item.get("pattern"),
                item.get("present", True),
            )


def run_checks(contract, mode, roots):
    failures, count = [], 0
    for ident, source, name, regex, present in checks(contract, mode):
        count += 1
        path = Path(roots[source]) / name
        where = f"{ident}: {source}:{name}"
        if not present:
            if path.exists():
                failures.append(f"{where}: exists, the contract expects it absent")
        elif not path.is_file():
            failures.append(f"{where}: file is missing")
        elif regex is not None and not re.search(
            regex, path.read_text(encoding="utf-8", errors="replace"), re.MULTILINE
        ):
            failures.append(f"{where}: no match for {regex!r}")
    if not count:
        failures.append(f"{mode}: the contract holds no check for this mode")
    return count, failures


def git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def fetch(contract, cache):
    """Clone every pinned source into cache; refuse a checkout that differs from its pin."""
    roots = {}
    for name, source in contract["sources"].items():
        root = Path(cache) / name
        if not root.is_dir():
            git("init", "-q", str(root))
            git(
                "fetch", "-q", "--depth", "1", source["url"], source["commit"], cwd=root
            )
            git("checkout", "-q", "FETCH_HEAD", cwd=root)
        head = git("rev-parse", "HEAD", cwd=root)
        if head != source["commit"]:
            raise ContractError(
                f"{root}: HEAD {head} is not the pin {source['commit']}"
            )
        if git("status", "--porcelain", cwd=root):
            raise ContractError(f"{root}: the checkout is modified")
        roots[name] = root
    return roots


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--contract",
        default=Path(__file__).resolve().parent.parent / "contract/interfaces.json",
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("upstream").add_argument("--cache", required=True)
    modes.add_parser(TREE).add_argument("--tree", required=True)
    args = parser.parse_args(argv)
    try:
        contract = load(args.contract)
        roots = {TREE: args.tree} if args.mode == TREE else fetch(contract, args.cache)
        count, failures = run_checks(contract, args.mode, roots)
    except ContractError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as error:
        print(f"error: {' '.join(error.cmd)}: {error.stderr.strip()}", file=sys.stderr)
        return 2
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    print(f"{args.mode}: {count} checks, {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
