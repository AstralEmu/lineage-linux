#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L44: the pinned PC Launcher3 quickstep compiles against lineage-24.0's SystemUI.

ROM run 50976684966 failed at Launcher3GoLib on six references to SystemUI APIs
lineage-24.0 does not ship (checked against LineageOS/android_frameworks_base
lineage-24.0): togglePhoneHub on the shared recents ISystemUiProxy, the
startLaunchIntentInNewDesk/moveTaskToDesk/moveTaskToNewDesk calls on the shell
IDesktopMode, the closeFloatingViews override of the launcher-side TIS binder,
and the dialog-stash flag of QuickStepContract. The module's Launcher3 patch set
binds the pin to the tree; this check holds every gap closed on the patched pin,
the adaptation anchors, and the Linux launcher entries of the contract (L35).

    check.py <Launcher3 checkout at the pin, with the patch set applied>
"""

import re
import sys
from pathlib import Path

ABSENCE = (
    (
        "phone-panel-binder",
        "the ISystemUiProxy has no phone panel: no binder call stays",
        r"systemUiProxy\?\.togglePhoneHub\(",
    ),
    (
        "new-desk-launch-binder",
        "no start-the-intent-in-a-new-desk binder call stays",
        r"desktopMode\?\.startLaunchIntentInNewDesk\(",
    ),
    (
        "desk-move-binder",
        "no move-to-desktop-by-id binder call stays",
        r"desktopMode\?\.moveTaskToDesk\(",
    ),
    (
        "desk-move-new-binder",
        "no create-and-move-to-new-desk binder call stays",
        r"desktopMode\?\.moveTaskToNewDesk\(",
    ),
    (
        "quick-actions-flag",
        "no quick-actions flag of QuickStepContract stays",
        r"SYSUI_STATE_QUICK_ACTIONS_SHOWING",
    ),
    (
        "dialog-stash-flag",
        "no dialog-stash flag of QuickStepContract stays",
        r"SYSUI_STATE_DIALOG_STASH_TASKBAR",
    ),
)
PRESENCE = (
    (
        "stash-fallback",
        "the taskbar stashes for every SystemUI dialog again",
        "quickstep/src/com/android/launcher3/taskbar/TaskbarDialogStash.kt",
        "return SYSUI_STATE_DIALOG_SHOWING",
    ),
    (
        "desk-move-adapted",
        "moving to a chosen desk delegates to the tree's moveToDesktop",
        "quickstep/src/com/android/quickstep/SystemUiProxy.kt",
        "desktopMode?.moveToDesktop(",
    ),
)
ENTRIES = (
    ("entry-package", 'PACKAGE = "'),
    ("entry-category", 'CATEGORY = "'),
    ("entry-keywords", 'EXTRA_KEYWORDS = "'),
    ("entry-categories", 'EXTRA_CATEGORIES = "'),
    ("entry-action-ids", 'EXTRA_ACTION_IDS = "'),
    ("entry-action-names", 'EXTRA_ACTION_NAMES = "'),
    ("entry-can-uninstall", 'EXTRA_CAN_UNINSTALL = "'),
    ("entry-task-prefix", 'TASK_PREFIX = "'),
)
LINUX_APPS = "src/com/android/launcher3/model/LinuxApps.kt"


def main():
    root = Path(sys.argv[1])
    quickstep = root / "quickstep/src"
    if not quickstep.is_dir():
        print(f"FAIL harness {quickstep} is missing")
        return 1
    sources = "\n".join(
        p.read_text(encoding="utf-8", errors="surrogateescape")
        for p in sorted(quickstep.rglob("*.kt")) + sorted(quickstep.rglob("*.java"))
    )
    checks = []
    binder = root / "quickstep/src/com/android/quickstep/sysuiconnection/TISBinder.kt"
    checks.append(
        (
            "floating-views-override",
            "no closeFloatingViews override of the TIS binder stays",
            binder.is_file()
            and "override fun closeFloatingViews("
            not in binder.read_text(encoding="utf-8", errors="surrogateescape"),
            True,
        )
    )
    for cid, desc, pattern in ABSENCE:
        checks.append((cid, desc, re.search(pattern, sources) is None, True))
    # the delegating move: the pre-existing moveToDesktop wrapper plus the adapted moveTaskToDesk
    proxy = (root / "quickstep/src/com/android/quickstep/SystemUiProxy.kt").read_text(
        encoding="utf-8", errors="surrogateescape"
    )
    checks.append(
        (
            "desk-move-adapted",
            PRESENCE[1][1],
            proxy.count("desktopMode?.moveToDesktop(") >= 2,
            True,
        )
    )
    stash = root / "quickstep/src/com/android/launcher3/taskbar/TaskbarDialogStash.kt"
    checks.append(
        (
            "stash-fallback",
            PRESENCE[0][1],
            stash.is_file() and PRESENCE[0][3] in stash.read_text(encoding="utf-8"),
            True,
        )
    )
    apps = root / LINUX_APPS
    for cid, anchor in ENTRIES:
        checks.append(
            (
                cid,
                f"the Linux launcher entry anchor {anchor} stays in LinuxApps.kt",
                apps.is_file() and anchor in apps.read_text(encoding="utf-8"),
                True,
            )
        )

    failed = 0
    for cid, desc, ok, _wanted in checks:
        if ok:
            print(f"ok {cid} {desc}")
        else:
            failed += 1
            print(f"FAIL {cid} {desc}")
    print(f"{len(checks)} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
