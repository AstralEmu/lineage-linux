#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L48: every Linux app PcWayland publishes is a launcher entry of its own.

The framework patch (modules/linux/patches/frameworks) makes
LauncherAppsService replace the publisher's holder activities (AppsActivity and
the LinuxApps1..40 aliases) with one entry per dynamic shortcut of the
LINUX_APP category (the .desktop entries), carrying the shortcut's label and
icon, and launch such an entry through the publisher shortcut, as the shortcut
itself would launch. The icon rides the LauncherActivityInfoInternal parcel
(core side) and LauncherActivityInfo reads it from there; before the first
publication the manifest entries stand, so no launcher ever shows an empty
package.

    check.py <frameworks/base checkout at its pin, with the patch set applied>
"""

import sys
from pathlib import Path

MARKS = (
    (
        "the list asks the shortcuts",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "withPcWaylandLaunchers(callingPackage, packageName, user,",
    ),
    (
        "the splice replaces the holders",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "if (!isPcWaylandHolder(previous.get(j).getActivityInfo())) {",
    ),
    (
        "the entries take the publisher category",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "LINUX_APPS_CATEGORY =",
    ),
    (
        "the entry label is the shortcut label",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "info.nonLocalizedLabel = shortcut.getShortLabel().toString();",
    ),
    (
        "the entry icon is the shortcut icon",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "linuxAppIcon(shortcut, user, callingPackage)",
    ),
    (
        "the icon comes from the shortcut store",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "mShortcutServiceInternal.getShortcutIconFd(userId, callingPackage,",
    ),
    (
        "the launch asks the publisher shortcut",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "mShortcutServiceInternal.createShortcutIntents(user.getIdentifier(),",
    ),
    (
        "the launch runs as the publisher starts a shortcut",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "startShortcutIntentsAsPublisher(callingActivityToken, shortcutIntents,",
    ),
    (
        "the manifest entries stand without shortcuts",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "if (!hasEntry) {",
    ),
    (
        "the icon travels the internal parcel",
        "core/java/android/content/pm/LauncherActivityInfoInternal.java",
        "mShortcutIcon = source.readTypedObject(Icon.CREATOR);",
    ),
    (
        "the icon is written to the parcel",
        "core/java/android/content/pm/LauncherActivityInfoInternal.java",
        "dest.writeTypedObject(mShortcutIcon, flags);",
    ),
    (
        "the launcher reads the icon back",
        "core/java/android/content/pm/LauncherActivityInfo.java",
        "return shortcutIcon.loadDrawable(mContext);",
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
    for label, relative, mark in MARKS:
        if mark not in (root / relative).read_text(encoding="utf-8"):
            print(f"FAIL: {label}: {mark!r} is missing from {relative}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
