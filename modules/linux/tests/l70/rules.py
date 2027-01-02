#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L70: each priv-app's privapp-permissions allowlist names exactly its privileged permissions.

usage: rules.py <frameworks core/res/AndroidManifest.xml> <checkout>...
"""

import re
import sys
from pathlib import Path
from xml.parsers import expat

ANDROID = "{http://schemas.android.com/apk/res/android}"
BLOCK = re.compile(r"^android_app\s*\{(.*?)^\}", re.DOTALL | re.MULTILINE)
PREBUILT = re.compile(r"^prebuilt_etc\s*\{(.*?)^\}", re.DOTALL | re.MULTILINE)


class Node:
    """One XML element, read with expat (no ElementTree on the input, as the l11 and l65 checks)."""

    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node] = []

    def get(self, name: str) -> str | None:
        return self.attrs.get(name)

    def iter(self, tag: str):
        if self.tag == tag:
            yield self
        for child in self.children:
            yield from child.iter(tag)


def parse_xml(path: Path) -> Node:
    """The root Node of an XML file (namespaced names come out as "{uri}local")."""
    root = Node("#document", {})
    stack = [root]
    parser = expat.ParserCreate(namespace_separator="}")

    def start(tag: str, attrs: dict[str, str]) -> None:
        node = Node(tag, {("{" + k if "}" in k else k): v for k, v in attrs.items()})
        stack[-1].children.append(node)
        stack.append(node)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _tag: stack.pop()
    parser.Parse(path.read_bytes(), True)
    return root


def field(block: str, key: str) -> str | None:
    found = re.search(rf'^\s*{key}:\s*"([^"]*)"', block, re.MULTILINE)
    return found.group(1) if found else None


def privileged_permissions(framework: Path) -> set[str]:
    levels = {}
    for node in parse_xml(framework).iter("permission"):
        levels[node.get(ANDROID + "name")] = (
            node.get(ANDROID + "protectionLevel") or "normal"
        )
    return {name for name, level in levels.items() if "privileged" in level.split("|")}


def required_field(block: str, key: str) -> str:
    """A string property a blueprint module must carry."""
    value = field(block, key)
    if value is None:
        raise SystemExit(f"FAIL a blueprint module has no {key}")
    return value


def requested(manifest: Path) -> tuple[str, set[str]]:
    root = parse_xml(manifest).children[0]
    names = {
        name
        for node in root.children
        if node.tag in ("uses-permission", "uses-permission-sdk-23")
        and (name := node.get(ANDROID + "name")) is not None
    }
    return root.get("package") or "", names


def check(checkout: Path, privileged: set[str]) -> list[str]:
    """The failures of every privileged android_app of one patched checkout."""
    failures = []
    blueprint = (checkout / "Android.bp").read_text(encoding="utf-8")
    apps = [b for b in BLOCK.findall(blueprint) if re.search(r"privileged:\s*true", b)]
    if not apps:
        return [
            f"{checkout.name}: no privileged android_app found (the rule reads none)"
        ]
    installed = {
        name: (src, b)
        for b in PREBUILT.findall(blueprint)
        if (name := field(b, "name")) is not None
        and (src := field(b, "src")) is not None
    }
    for block in apps:
        name = required_field(block, "name")
        package, want = requested(checkout / required_field(block, "manifest"))
        want &= privileged
        listing = re.search(r"required:\s*\[(.*?)\]", block, re.DOTALL)
        required = re.findall(r'"([^"]+)"', listing.group(1) if listing else "")
        files = [
            installed[r]
            for r in required
            if r in installed and 'sub_dir: "permissions"' in installed[r][1]
        ]
        if not files:
            failures.append(
                f"{name}: no permissions prebuilt_etc in its required list, it requests {sorted(want)}"
            )
            continue
        listed = set()
        for src, blk in files:
            if "system_ext_specific: true" not in blk:
                failures.append(
                    f"{name}: {src} is not system_ext_specific (the app is)"
                )
            for entry in parse_xml(checkout / src).iter("privapp-permissions"):
                if entry.get("package") == package:
                    listed |= {p.get("name") for p in entry.iter("permission")}
        if not listed and want:
            failures.append(
                f"{name}: no <privapp-permissions package={package}> entry, it requests {sorted(want)}"
            )
        for perm in sorted(want - listed):
            failures.append(
                f"{name}: {perm} is privileged, requested and not in the allowlist"
            )
        for perm in sorted(listed - want):
            failures.append(
                f"{name}: {perm} is in the allowlist and not a privileged permission it requests"
            )
        print(f"ok {name}: {sorted(want)}" if not failures else f"checked {name}")
    return failures


def main() -> int:
    privileged = privileged_permissions(Path(sys.argv[1]))
    failures = []
    for arg in sys.argv[2:]:
        failures += check(Path(arg), privileged)
    for line in failures:
        print("FAIL " + line, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
