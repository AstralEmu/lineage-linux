#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L35: the launcher entries of the Linux apps carry their own name and icon.

Reads the pinned PcWayland and PC Launcher3 checkouts plus the repository files
that ship them (contract/interfaces.json and modules/linux/manifest.xml) and
reports one line per check, "ok <id> <what>" or "FAIL <id> <what>: <reason>", so
a red run can name the check that had to bite. Nothing here starts a container,
a compositor or a device: every check is a fact of the pinned sources and the
wiring the tools generate from the contract.

  check.py <PcWayland checkout> <Launcher3 checkout>
           [--contract FILE] [--manifest FILE]
"""

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
A = "http://schemas.android.com/apk/res/android"
CHECKS: list[tuple[str, str, Callable[..., list[str] | None]]] = []
MANIFEST_PATH = Path()
FORK = "mateusseiboth/android_packages_apps_Launcher3"
BASE = "LineageOS/android_packages_apps_Launcher3"


def check(ident, what):
    def register(fn):
        CHECKS.append((ident, what, fn))
        return fn

    return register


class App:
    def __init__(self, root):
        self.root = Path(root)
        self.files = {}

    def read(self, rel):
        if rel not in self.files:
            path = self.root / rel
            self.files[rel] = (
                path.read_text(encoding="utf-8") if path.is_file() else None
            )
        return self.files[rel]

    def need(self, rel, *needles):
        """(text, missing): the file, and every needle that is not in it."""
        text = self.read(rel)
        if text is None:
            return None, [f"{rel} is missing"]
        return text, [n for n in needles if n not in text]


WAYLAND = "src/org/lineageos/pcwayland"
SHORTCUT_SYNC = WAYLAND + "/ShortcutSync.kt"
SHORTCUT_PLAN = "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt"
APPCATALOG = WAYLAND + "/AppCatalog.kt"
LINUX_APPS = "src/com/android/launcher3/model/LinuxApps.kt"


@check("W1", "the Linux module pins the PC Launcher3 fork")
def w1(w, la, contract):
    module = next(
        (m for m in contract["modules"] if m["name"] == "linux"),
        None,
    )
    if not isinstance(module, dict):
        return ["the contract declares no linux module"]
    if "Launcher3" not in module["sources"]:
        return ["the linux module does not pin Launcher3"]
    source = contract["sources"].get("Launcher3")
    if not isinstance(source, dict):
        return ["the contract declares no Launcher3 source"]
    tail = source["url"].removesuffix(".git").rstrip("/").split("/")[-2:]
    if "/".join(tail) != FORK:
        return [f"Launcher3 is not the PC fork ({source['url']})"]
    return None


@check("W2", "the local manifest removes the tree's launcher and pins the fork")
def w2(w, la, contract):
    path = contract["sources"].get("Launcher3", {}).get("path")
    if path != "packages/apps/Launcher3":
        return [f"Launcher3 takes {path} in the tree"]
    if contract["sources"]["Launcher3"].get("replaces") != BASE:
        return ["the contract does not name the launcher it replaces"]
    # The local manifest is the file this repository generates and validates with
    # expat at generation time, not untrusted input.
    root = ElementTree.parse(MANIFEST_PATH).getroot()  # nosec B314
    events = [
        (element.tag, element.get("name"))
        for element in root
        if "Launcher3" in (element.get("name") or "")
    ]
    if not any(tag == "project" for tag, _ in events):
        return ["the manifest carries no Launcher3 project"]
    if not any(tag == "remove-project" and name == BASE for tag, name in events):
        return [f"the manifest does not remove the tree's launcher ({BASE})"]
    index = events.index(("project", FORK))
    if events[:index].count(("remove-project", BASE)) != 1:
        return ["the base remove does not precede the fork's project"]
    return None


@check("W3", "the model is documented as present once the fork is in the tree")
def w3(w, la, contract):
    entry = next(
        (
            item
            for item in contract["tree"]
            if item.get("file")
            == "packages/apps/Launcher3/src/com/android/launcher3/model/LinuxApps.kt"
            and item.get("present") is True
        ),
        None,
    )
    if entry is None:
        return ["the contract's tree checks no longer prove the model present"]
    return None


@check("N1", "each launcher entry is named by its Linux app")
def n1(w, la, contract):
    _, missing = w.need(
        SHORTCUT_SYNC,
        ".setShortLabel(shortcut.label)",
        ".setLongLabel(shortcut.label)",
    )
    return missing


@check("N2", "the name is the desktop entry's Name, told apart when repeated")
def n2(w, la, contract):
    _, missing = w.need(
        SHORTCUT_PLAN,
        "return app.name + flatpakMark + containerMark",
        'if (isFlatpakTwin) " (Flatpak)" else ""',
        "val repeated = runnable.filter { !it.isHidden }.groupBy { it.name }",
    )
    return missing


@check("N3", "each launcher entry carries its Linux app's icon")
def n3(w, la, contract):
    _, missing = w.need(
        SHORTCUT_SYNC,
        ".setIcon(catalog.iconFor(shortcut))",
    )
    missing += w.need(
        APPCATALOG,
        "bitmapFor(shortcut.id)?.let { Icon.createWithBitmap(it) }"
        " ?: Icon.createWithBitmap(letterTile(shortcut.label))",
    )[1]
    return missing


@check("N4", "the icon is rendered to a launcher-sized bitmap, a tile when none")
def n4(w, la, contract):
    _, missing = w.need(
        APPCATALOG,
        "private const val SVG_SIZE = 192",
        '"png" to { bytes -> BitmapFactory.decodeByteArray(bytes, 0, bytes.size) }',
        '"svg" to { bytes -> Svg.parse(bytes.decodeToString())?.let {'
        " SvgRenderer.render(it, SVG_SIZE) } }",
        "bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)",
    )
    missing += w.need(
        SHORTCUT_SYNC,
        'private val DRAWN_FORMATS = setOf("png", "svg")',
    )[1]
    return missing


@check("N5", "the holder slots stay hidden and a removed app loses its slot")
def n5(w, la, contract):
    _, missing = la.need(
        LINUX_APPS,
        "apps.removePackage(PACKAGE, user)",
    )
    missing += w.need(
        SHORTCUT_SYNC,
        "shortcuts.disableShortcuts(plan.remove.toList())",
    )[1]
    missing += la.need(
        "src/com/android/launcher3/AppFilter.java",
        "!LinuxApps.isHolder(app)",
    )[1]
    return missing


def main(argv):
    # The single-letter names of the other suites' checks read badly here: full words.
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wayland")
    parser.add_argument("launcher")
    parser.add_argument("--contract", default=str(ROOT / "contract/interfaces.json"))
    parser.add_argument("--manifest", default=str(ROOT / "modules/linux/manifest.xml"))
    args = parser.parse_args(argv)
    try:
        contract = json.loads(Path(args.contract).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        print(f"the contract is not JSON: {error}", file=sys.stderr)
        return 2
    global MANIFEST_PATH
    MANIFEST_PATH = Path(args.manifest)
    wayland, launcher = App(args.wayland), App(args.launcher)
    failures = 0
    for ident, what, fn in CHECKS:
        try:
            problems = fn(wayland, launcher, contract) or []
        except (json.JSONDecodeError, ElementTree.ParseError, OSError) as error:
            problems = [repr(error)]
        if problems:
            failures += 1
            print(f"FAIL {ident} {what}: {'; '.join(problems)}")
        else:
            print(f"ok {ident} {what}")
    print(f"{len(CHECKS)} checks, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
