#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L48: every Linux app PcWayland publishes is a launcher entry of its own.

The framework patches (modules/linux/patches/frameworks) make
LauncherAppsService replace the publisher's holder activities (AppsActivity and
the LinuxApps1..40 aliases) with one entry per dynamic shortcut of the
LINUX_APP category (the .desktop entries), carrying the shortcut's label and
icon, and launch such an entry through the publisher shortcut, as the shortcut
itself would launch. The icon rides the LauncherActivityInfoInternal parcel
(core side) and LauncherActivityInfo reads it from there. The holders are
never listed, published apps or not (owner: no generic entry, ever). A launcher that starts an entry plainly (an explicit activity intent
on the synthesized class, LauncherApps not involved) is taken over by
ActivityTaskManagerService and the same publisher shortcut starts, under the
publisher identity, the launcher staying the caller the shortcut service
judges the access with.

    check.py <frameworks/base checkout at its pin, with the patch set applied>
"""

import sys
from pathlib import Path

MARKS = (
    (
        "the activity start service of another package can name the class",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "public final class PcWaylandLaunchers {",
    ),
    (
        "and call its plain-start entry",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "public static Integer startPlainEntry(",
    ),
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
        "no generic entry is ever listed: every way out of the splice is without the holders",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "return new ParceledListSlice<>(entries); // never a holder",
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
        "the holders leave the list before any shortcut is asked",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "// The holders are never entries, published apps or not: no generic Linux entry.",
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
    (
        "the entry rule is shared with the plain starts",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "static String linuxAppShortcutId(ActivityInfo info)",
    ),
    (
        "the plain start of an entry is redirected",
        "services/core/java/com/android/server/wm/ActivityTaskManagerService.java",
        "PcWaylandLaunchers.startPlainEntry(intent.getComponent(),",
    ),
    (
        "the redirect answers with the publisher launch",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "startActivitiesAsPackage(null /* callingActivityToken */",
    ),
    (
        "the redirect keeps the caller the shortcut access is judged with",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "shortcuts.createShortcutIntents(userId, callingPackage,",
    ),
    (
        "the plain start reads the one entry rule",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "LauncherAppsService.LauncherAppsImpl.linuxAppShortcutId(probe)",
    ),
    (
        "the consent grant is built for a plain start",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "ActivityOptions.makeBasic().setPendingIntentBackgroundActivityStartMode(",
    ),
    (
        "an explicit launch mode is kept as the caller set it",
        "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
        "MODE_BACKGROUND_ACTIVITY_START_SYSTEM_DEFINED",
    ),
    (
        "the entry class carries the icon identity",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "LINUX_APPS_ID_MARKER, shortcut.getId(), linuxAppIconStamp(iconBitmap));",
    ),
    (
        "the icon identity digests the decoded pixels, not the shortcut bitmap path",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "bitmap.copyPixelsToBuffer(pixels);",
    ),
    (
        "an entry without a readable icon is not listed",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "// Never an entry with a fallback icon: no readable icon, no entry.",
    ),
    (
        "the entry id is free of the icon identity",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "? LinuxAppEntryIdentity.shortcutId(info.name, LINUX_APPS_LAUNCH_ACTIVITY,",
    ),
    (
        "the entry id ignores the icon stamp behind the last marker",
        "services/core/java/com/android/server/pm/LinuxAppEntryIdentity.java",
        "if (last > 0 && isStamp(rest, last + 1)) {",
    ),
    (
        "the entry takes the icon resource of its slot, the one a launcher reads from the activity info",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "info.icon = linuxAppIconResource(appInfo, shortcut);",
    ),
    (
        "the slot resource is looked up by name in the publisher package",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "resources.getIdentifier(name, LinuxAppIconSlot.RESOURCE_TYPE,",
    ),
    (
        "the slot is the one the publisher wrote in the shortcut extras",
        "services/core/java/com/android/server/pm/LauncherAppsService.java",
        "extras.getInt(LinuxAppIconSlot.EXTRA, LinuxAppIconSlot.NONE)",
    ),
    (
        "the slot resource name is one rule for every slot",
        "services/core/java/com/android/server/pm/LinuxAppIconSlot.java",
        "static String resourceName(int slot) {",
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
