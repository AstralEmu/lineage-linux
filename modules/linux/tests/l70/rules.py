# SPDX-License-Identifier: Apache-2.0
"""L70: each priv-app's privapp-permissions allowlist names exactly its privileged permissions.

usage: rules.py <frameworks core/res/AndroidManifest.xml> <checkout>...
"""
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ANDROID = "{http://schemas.android.com/apk/res/android}"
BLOCK = re.compile(r"^android_app\s*\{(.*?)^\}", re.S | re.M)
PREBUILT = re.compile(r"^prebuilt_etc\s*\{(.*?)^\}", re.S | re.M)


def field(block: str, key: str) -> str | None:
    found = re.search(rf'^\s*{key}:\s*"([^"]*)"', block, re.M)
    return found.group(1) if found else None


def privileged_permissions(framework: Path) -> set[str]:
    levels = {}
    for node in ET.parse(framework).getroot().iter("permission"):
        levels[node.get(ANDROID + "name")] = node.get(ANDROID + "protectionLevel") or "normal"
    return {name for name, level in levels.items() if "privileged" in level.split("|")}


def requested(manifest: Path) -> tuple[str, set[str]]:
    root = ET.parse(manifest).getroot()
    names = {
        node.get(ANDROID + "name")
        for node in root
        if node.tag in ("uses-permission", "uses-permission-sdk-23")
    }
    return root.get("package"), names


def check(checkout: Path, privileged: set[str]) -> list[str]:
    """The failures of every privileged android_app of one patched checkout."""
    failures = []
    blueprint = (checkout / "Android.bp").read_text(encoding="utf-8")
    apps = [b for b in BLOCK.findall(blueprint) if re.search(r"privileged:\s*true", b)]
    if not apps:
        return [f"{checkout.name}: no privileged android_app found (the rule reads none)"]
    installed = {field(b, "name"): (field(b, "src"), b) for b in PREBUILT.findall(blueprint)}
    for block in apps:
        name = field(block, "name")
        package, want = requested(checkout / field(block, "manifest"))
        want &= privileged
        required = re.findall(r'"([^"]+)"', (re.search(r"required:\s*\[(.*?)\]", block, re.S) or [None, ""])[1])
        files = [installed[r] for r in required if r in installed and 'sub_dir: "permissions"' in installed[r][1]]
        if not files:
            failures.append(f"{name}: no permissions prebuilt_etc in its required list, it requests {sorted(want)}")
            continue
        listed = set()
        for src, blk in files:
            if "system_ext_specific: true" not in blk:
                failures.append(f"{name}: {src} is not system_ext_specific (the app is)")
            allow = ET.parse(checkout / src).getroot()
            for entry in allow.iter("privapp-permissions"):
                if entry.get("package") == package:
                    listed |= {p.get("name") for p in entry.iter("permission")}
        if not listed and want:
            failures.append(f"{name}: no <privapp-permissions package={package}> entry, it requests {sorted(want)}")
        for perm in sorted(want - listed):
            failures.append(f"{name}: {perm} is privileged, requested and not in the allowlist")
        for perm in sorted(listed - want):
            failures.append(f"{name}: {perm} is in the allowlist and not a privileged permission it requests")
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
