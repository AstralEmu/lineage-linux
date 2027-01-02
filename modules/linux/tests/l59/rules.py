#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L59: the launchers list real desktop applications only.

pc-containerd lists every .desktop entry the Desktop Entry spec leaves shown; the
publisher decides what ANDROID lists (any launcher, L48's entries). The owner's
rule (L59): one entry per real desktop application, with its real name and real
icon, never a generic or non-app entry. The desktop vocabulary decides, no
package list:

- a NoDisplay=true entry opens files but has no launcher entry (the daemon flags it);
- a settings entry -- the preferences editor of an app -- carries only settings
  categories and the toolkit/desktop names, and no app category: no entry;
- of one program, the canonical entry (its desktop id is the program name, the id
  a wayland app_id names) is that program's single entry; the program's other
  launchers (its server, the same binary with a flag) are not apps of their own.
  When no entry names the program, every entry lists: a suite's modes are apps,
  and the apk containers carry no AppStream data that would group them;
- a Flatpak install is a package of its own: every entry it ships lists.

The same rule serves plan and catalog, so ShortcutSync's published entries and
PcWayland's own app list (the desktop mode's app view) hold one identical set.

    rules.py <patched PcWayland checkout at its pins>
"""

import sys
from pathlib import Path

CHECKS = (
    (
        "publish",
        "the plan publishes only the launcher entries",
        "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt",
        "val shortcuts = launcherEntries(entries)",
    ),
    (
        "rule",
        "the launcher rule is shared, not a detail of the plan",
        "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt",
        "fun launcherEntries(entries: List<AppShortcut>): List<AppShortcut> {",
    ),
    (
        "settings",
        "a settings entry (preferences editor) carries no app category",
        "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt",
        'it.endsWith("Settings")',
    ),
    (
        "canonical",
        "of one program the canonical entry is the entry, its other launchers do not list",
        "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt",
        "group.firstOrNull { it.app.id.equals(programOf(it.app.argv), ignoreCase = true) }",
    ),
    (
        "flatpak",
        "a Flatpak install keeps every entry it ships",
        "core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt",
        "partition { it.app.isFlatpak }",
    ),
    (
        "appcatalog",
        "the compositor's own app list (desktop mode) shows the same set",
        "src/org/lineageos/pcwayland/AppCatalog.kt",
        "ShortcutPlan.launcherEntries(entries())",
    ),
    (
        "readme",
        "the pin README states the real-applications rule",
        "README.md",
        "real desktop applications",
    ),
    (
        "svg-readme",
        "the pin README states the SVG transform rule",
        "README.md",
        "a sign starts the next number",
    ),
    (
        "slot-rule",
        "an app keeps its icon slot, a newcomer takes the lowest free one",
        "core/src/org/lineageos/pcwayland/core/IconSlots.kt",
        "fun assign(ids: List<String>, previous: Map<String, Int>, capacity: Int): Map<String, Int> {",
    ),
    (
        "slot-extras",
        "the published shortcut carries its slot, the key the framework reads",
        "src/org/lineageos/pcwayland/ShortcutSync.kt",
        "putInt(IconSlots.EXTRA_ICON_SLOT, slot)",
    ),
    (
        "slot-capacity",
        "the slots given are bounded by the slot resources the APK ships",
        "src/org/lineageos/pcwayland/ShortcutSync.kt",
        "context.resources.getInteger(R.integer.linux_app_icon_slots)",
    ),
    (
        "overlay-own-package",
        "the overlay targets the publisher's own package",
        "icons/src/org/lineageos/pcwaylandicons/IconStaging.kt",
        "FabricatedOverlay(OVERLAY_NAME, IconTransfer.TARGET_PACKAGE)",
    ),
    (
        "overlay-slot-resource",
        "each used slot resource is replaced by the app's icon file",
        "icons/src/org/lineageos/pcwaylandicons/IconStaging.kt",
        'IconSlots.RESOURCE_TYPE}/${IconSlots.resourceName(slot)}"',
    ),
    (
        "overlay-session-fd",
        "the image descriptor comes from a type the overlay daemon reads: a session staging file",
        "icons/src/org/lineageos/pcwaylandicons/IconStaging.kt",
        "val reader = session.openRead(name)",
    ),
    (
        "overlay-session-abandoned",
        "the session is abandoned, nothing is installed",
        "icons/src/org/lineageos/pcwaylandicons/IconStaging.kt",
        "runCatching { installer.abandonSession(id) }",
    ),
    (
        "overlay-permission",
        "the icons package, not the compositor, may commit an overlay",
        "icons/AndroidManifest.xml",
        "android.permission.CHANGE_OVERLAY_PACKAGES",
    ),
    (
        "icons-package",
        "the icons package is a module of its own, platform-signed, in the pin's Android.bp",
        "Android.bp",
        'name: "PcWaylandIcons",',
    ),
    (
        "icons-manifest",
        "the icons package has its own manifest and its own package name",
        "Android.bp",
        'manifest: "icons/AndroidManifest.xml",',
    ),
    (
        "icons-no-compositor-resources",
        "the icons package ships none of the compositor's resources (the default res/ would)",
        "Android.bp",
        "resource_dirs: [],",
    ),
    (
        "icons-package-name",
        "the icons package is org.lineageos.pcwaylandicons",
        "icons/AndroidManifest.xml",
        'package="org.lineageos.pcwaylandicons"',
    ),
    (
        "icons-permission-signature",
        "the permission that guards the icons service is signature level",
        "icons/AndroidManifest.xml",
        'android:protectionLevel="signature"',
    ),
    (
        "icons-service-guarded",
        "the icons service is reachable only behind that permission",
        "icons/AndroidManifest.xml",
        'android:permission="org.lineageos.pcwaylandicons.permission.FILL"',
    ),
    (
        "icons-validates",
        "the service accepts an icon only inside the bounds the transfer rule sets",
        "icons/src/org/lineageos/pcwaylandicons/IconService.kt",
        "IconTransfer.acceptable(",
    ),
    (
        "icons-count-checked",
        "the commit applies only when every icon of the batch arrived",
        "icons/src/org/lineageos/pcwaylandicons/IconStaging.kt",
        "check(descriptors.size == expected)",
    ),
    (
        "transfer-unit-test",
        "the transfer bounds are judged by a unit test of the core",
        "core/tests/org/lineageos/pcwayland/core/IconTransferTest.kt",
        "fun anIconBeyondTheBoundIsRefused()",
    ),
    (
        "client-binds",
        "the compositor hands its icons to the icons package through a bound service",
        "src/org/lineageos/pcwayland/IconOverlay.kt",
        "context.bindService(",
    ),
    (
        "client-permission",
        "the compositor holds the permission that guards the icons service",
        "AndroidManifest.xml",
        "org.lineageos.pcwaylandicons.permission.FILL",
    ),
    (
        "icons-readme",
        "the pin README states the icons package",
        "README.md",
        "PcWaylandIcons",
    ),
    (
        "overlay-failed-unpublished",
        "an overlay that cannot be committed publishes nothing new, never a placeholder entry",
        "src/org/lineageos/pcwayland/ShortcutSync.kt",
        "if (!iconOverlay.apply(icons)) return",
    ),
    (
        "tile-fallback",
        "an app without a drawable icon shows the tile of its name, not a shared glyph",
        "src/org/lineageos/pcwayland/AppCatalog.kt",
        "fun iconFileFor(shortcut: AppShortcut): File {",
    ),
    (
        "slot-unit-test",
        "the slot rule is judged by a unit test of the core",
        "core/tests/org/lineageos/pcwayland/core/IconSlotsTest.kt",
        "fun anAppKeepsItsSlotWhenOthersComeAndGo()",
    ),
    (
        "slot-readme",
        "the pin README states the icon slots",
        "README.md",
        "placeholder slots",
    ),
)

# The holder activity has no screen (owner order 2027-01-02): every Linux app is a complete app of its
# own, and no generic "Linux apps" list, title bar or refresh button is ever shown.
HOLDER = "src/org/lineageos/pcwayland/AppsActivity.kt"
HOLDER_PRESENT = (
    (
        "holder-refreshes",
        "opened by anything, the holder refreshes the entries in the background",
        HOLDER,
        "ShortcutSync(context).run()",
    ),
    (
        "holder-closes",
        "the holder closes at once",
        HOLDER,
        "finish()",
    ),
    (
        "holder-no-ui-theme",
        "the holder declares the no-display theme: no window, no title bar",
        "AndroidManifest.xml",
        'android:theme="@android:style/Theme.NoDisplay"',
    ),
)
HOLDER_ABSENT = (
    ("holder-no-list", "the holder has no list", HOLDER, "ListView"),
    ("holder-no-content", "the holder sets no content view", HOLDER, "setContentView"),
    (
        "holder-no-refresh-button",
        "the holder has no menu, so no refresh button",
        HOLDER,
        "onCreateOptionsMenu",
    ),
    (
        "holder-no-refresh-string",
        "the refresh button label is gone",
        "res/values/strings.xml",
        "apps_refresh",
    ),
)
# What the compositor (android.uid.system, domain system_app) must no longer do or hold: an
# overlay commit from it sends a descriptor of a type it may not read (console 156ea02, avc denied
# read apk_tmp_file) and takes system_server down with it.
ABSENT = (
    (
        "client-no-overlay",
        "the compositor builds no overlay: no FabricatedOverlay in its icon client",
        "src/org/lineageos/pcwayland/IconOverlay.kt",
        "FabricatedOverlay",
    ),
    (
        "client-no-session",
        "the compositor stages nothing in a package-installer session",
        "src/org/lineageos/pcwayland/IconOverlay.kt",
        "PackageInstaller",
    ),
    (
        "client-permission-moved",
        "the compositor no longer requests CHANGE_OVERLAY_PACKAGES",
        "AndroidManifest.xml",
        "android.permission.CHANGE_OVERLAY_PACKAGES",
    ),
    (
        "icons-own-uid",
        "the icons package has a uid of its own (platform_app), not the system uid",
        "icons/AndroidManifest.xml",
        "sharedUserId",
    ),
)
HOLDER_FILES_GONE = ("res/layout/activity_apps.xml", "res/layout/item_app.xml")

# Order rules: the first anchor must sit before the second in the file.
ORDERED = (
    (
        "overlay-first",
        "the overlay that fills the slots is applied before the shortcuts that name them",
        "src/org/lineageos/pcwayland/ShortcutSync.kt",
        "iconOverlay.apply(icons)",
        "shortcuts.setDynamicShortcuts(infos)",
    ),
)


def read(path):
    """The text of a file; a file a patch should have added and did not reads as empty: its anchor fails."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(sys.argv[1])
    if not root.is_dir():
        print(f"{root}: no such directory", file=sys.stderr)
        return 2
    failed = 0
    for ident, label, relative, mark in CHECKS:
        if mark not in read(root / relative):
            print(f"FAIL {ident}: {label}: {mark!r} is missing from {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")

    # The icons: an SVG icon the launcher can show needs the number grammar in
    # the transforms (the console report of Discover, L59). Checks 1-2 must sit
    # in the file, the third must have left it.
    svg_checks = (
        (
            "svg-numbers",
            "the rule the SVG icons render by: a sign starts the next number",
            "core/src/org/lineageos/pcwayland/core/SvgGeometry.kt",
            "private fun numbersOf(text: String): List<Double>",
        ),
        (
            "svg-parse",
            "the transform builder receives the grammar's numbers",
            "core/src/org/lineageos/pcwayland/core/SvgGeometry.kt",
            "numbersOf(match.groupValues[2])",
        ),
        (
            "svg-split-gone",
            "the old separator split that lost the signed pairs is gone",
            "core/src/org/lineageos/pcwayland/core/SvgGeometry.kt",
            "split(SEPARATOR).mapNotNull { it.toDoubleOrNull() }",
        ),
    )
    for index, (ident, label, relative, mark) in enumerate(svg_checks):
        present = mark in read(root / relative)
        wanted = index < 2
        good = present == wanted
        if not good:
            state = "missing from" if wanted else "still in"
            print(f"FAIL {ident}: {label}: {mark!r} {state} {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")

    for ident, label, relative, first, second in ORDERED:
        text = read(root / relative)
        before, after = text.find(first), text.find(second)
        if before < 0 or after < 0 or before > after:
            print(
                f"FAIL {ident}: {label}: {first!r} must come before {second!r} in {relative}"
            )
            failed += 1
            continue
        print(f"ok {ident}: {label}")

    for ident, label, relative, mark in HOLDER_PRESENT:
        if mark not in read(root / relative):
            print(f"FAIL {ident}: {label}: {mark!r} is missing from {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")
    for ident, label, relative, mark in HOLDER_ABSENT:
        if mark in read(root / relative):
            print(f"FAIL {ident}: {label}: {mark!r} is still in {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")
    for ident, label, relative, mark in ABSENT:
        if mark in read(root / relative):
            print(f"FAIL {ident}: {label}: {mark!r} is still in {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")
    for relative in HOLDER_FILES_GONE:
        ident = "holder-layout-gone:" + relative
        if (root / relative).exists():
            print(
                f"FAIL {ident}: the holder's screen layout is gone: {relative} still exists"
            )
            failed += 1
            continue
        print(f"ok {ident}")

    total = (
        len(CHECKS)
        + len(svg_checks)
        + len(ORDERED)
        + len(HOLDER_PRESENT)
        + len(HOLDER_ABSENT)
        + len(ABSENT)
        + len(HOLDER_FILES_GONE)
    )
    print(f"{total} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
