#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L25: the checks of the self-decorated windows patch, one ok/FAIL line each.

  check_l25.py <patched-frameworks-root> <pcwayland-fixtures-dir>

The patched root carries the pin content of the three files the patch touches,
with modules/linux/patches/frameworks/0003 applied. The pcwayland fixtures
carry the manifest and WindowHub excerpts the contract leans on. One failing
check leaves the script with exit 1 naming its id; the unit test
(tests/test_l25_self_decorated.py) runs this script and proves each check
bites by mutating one anchor of a copy.
"""

import sys
from pathlib import Path

PROPERTY = "org.lineageos.desktop.PROPERTY_SELF_DECORATED"
READER = "public boolean isAppSelfDecorated(@NonNull TaskInfo taskInfo)"

CHECKS = []


def check(ident, what):
    def register(fn):
        CHECKS.append((ident, what, fn))
        return fn
    return register


@check("P1", "the policy declares the app property and reads it per component")
def c1(policy, decor, vm, pw):
    for needle in (
        PROPERTY,
        READER,
        "mSelfDecoratedCache",
        "getPackageManager().getProperty(",
        "taskInfo.realActivity != null",
        "component.flattenToString()",
    ):
        if needle not in policy:
            return "missing %r" % needle
    return None


@check("P2", "the refactor decor sends freeform self-decorated tasks to NO_CAPTION")
def c2(policy, decor, vm, pw):
    arm = decor.index("desktopModeCompatPolicy.isAppSelfDecorated(taskInfo)")
    header = decor.index("taskInfo.isFreeform -> CaptionController.CaptionType.APP_HEADER")
    if arm >= header:
        return "the self-decorated arm must decide before the APP_HEADER arm"
    if "CaptionController.CaptionType.NO_CAPTION" not in decor:
        return "NO_CAPTION is gone"
    if "taskInfo.isDragResizable(inFullImmersive)" not in decor:
        return "the drag-resize path of the decoration surface is gone"
    return None


@check("P3", "the legacy decor path skips self-decorated tasks")
def c3(policy, decor, vm, pw):
    check_pos = vm.index("mDesktopModeCompatPolicy.isAppSelfDecorated(taskInfo)")
    refactor = vm.index("ENABLE_WINDOW_DECORATION_REFACTOR.isTrue()")
    helper = vm.index("mCaptionVisibilityHelper.shouldCreateCaption(taskInfo")
    if check_pos < refactor:
        return "the refactor short-circuit must stay first"
    if check_pos >= helper:
        return "the legacy path must skip self-decorated tasks before the visibility helper"
    return None


@check("P4", "the PcWayland side of the contract is unchanged")
def c4(policy, decor, vm, pw):
    manifest = (pw / "Manifest-properties.xml").read_text(encoding="utf-8")
    if 'android:name="' + PROPERTY + '"' not in manifest:
        return "the manifest property is gone"
    if 'android:value="true"' not in manifest:
        return "the property value is not true"
    if ".SelfDecoratedWindowActivity" not in manifest:
        return "SelfDecoratedWindowActivity is gone"
    frames = (pw / "WindowHub-frames.kt").read_text(encoding="utf-8")
    if "SelfDecoratedWindowActivity::class.java, captionDp = 0" not in frames:
        return "the self-decorated frame lost its zero caption reservation"
    return None


def main(argv):
    if len(argv) != 3:
        sys.exit("usage: check_l25.py <patched-frameworks-root> <pcwayland-fixtures-dir>")
    root = Path(argv[1])
    pw = Path(argv[2])
    policy = root.joinpath(
        "core/java/com/android/internal/policy/DesktopModeCompatPolicy.java").read_text(
        encoding="utf-8")
    decor = root.joinpath(
        "libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DefaultWindowDecoration.kt"
    ).read_text(encoding="utf-8")
    vm = root.joinpath(
        "libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DesktopModeWindowDecorViewModel.java"
    ).read_text(encoding="utf-8")
    bad = 0
    for ident, what, fn in CHECKS:
        try:
            reason = fn(policy, decor, vm, pw)
        except (OSError, ValueError) as err:
            reason = str(err)
        if reason is None:
            print("ok %s %s" % (ident, what))
        else:
            print("FAIL %s %s: %s" % (ident, what, reason), file=sys.stderr)
            bad += 1
    if bad:
        sys.exit("%d failing check(s)" % bad)


if __name__ == "__main__":
    main(sys.argv)