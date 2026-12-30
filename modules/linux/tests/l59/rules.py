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
)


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
        if mark not in (root / relative).read_text(encoding="utf-8"):
            print(f"FAIL {ident}: {label}: {mark!r} is missing from {relative}")
            failed += 1
            continue
        print(f"ok {ident}: {label}")
    print(f"{len(CHECKS)} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
