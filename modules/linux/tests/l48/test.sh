#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L48: every Linux app PcWayland publishes (a .desktop entry behind a dynamic
# shortcut of the LINUX_APP category) is a launcher entry of its own, label and
# icon included, for any launcher, with no launcher fork and no per-launcher
# code. The holder activities of the manifest are not entries; before the first
# publication the manifest entries stand.
#
# Fetches the pinned frameworks/base and PcWayland (contract/interfaces.json),
# applies the module patch set in file-name order and checks the three
# framework files: modules/linux/tests/l48/entries_check.py holds the checks; this
# script proves the check bites by taking one anchor off a copied checkout, and
# proves a stale patch no longer applies, as the build would refuse it.
#
# Nothing here starts a compositor, a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l48-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r fw_url fw_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["frameworks"]
print(source["url"], source["commit"])
PY
)
read -r pw_url pw_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${fw_pin}" || die "the frameworks pin is not a commit"
grep -Eq '^[0-9a-f]{40}$' <<< "${pw_pin}" || die "the PcWayland pin is not a commit"

cache=${L48_CACHE:-$HOME/.cache}/lineage-linux/l48

fetch() { # <url> <commit> <dest>
    if [ ! -d "$3/.git" ]; then
        mkdir -p "$3"
        git -C "$3" init -q
        git -C "$3" fetch -q --depth 1 "$1" "$2"
        git -C "$3" checkout -q FETCH_HEAD
    fi
    [ "$(git -C "$3" rev-parse HEAD)" = "$2" ] || die "$3 is not at the pin $2: remove it"
    [ -z "$(git -C "$3" status --porcelain)" ] || die "$3: the pin checkout is modified"
}
base=${cache}/frameworks
pcwayland=${cache}/PcWayland
fetch "${fw_url}" "${fw_pin}" "${base}"
fetch "${pw_url}" "${pw_pin}" "${pcwayland}"

# The publisher category the entries come from, read from the pinned PcWayland.
grep -Fq 'CATEGORY_LINUX_APP = "org.lineageos.pcwayland.category.LINUX_APP"' \
    "${pcwayland}/src/org/lineageos/pcwayland/ShortcutSync.kt" \
    || die "the pinned PcWayland publishes another category than the patch consumes"

setdir=${root}/modules/linux/patches/frameworks
set -- "${setdir}"/*.patch
[ -f "$1" ] || die "the frameworks patch set is empty"

prepare() { # <dest>: a pristine copy of the pin with the patch set applied
    cp -a "${base}" "$1"
    # The set is an ordered chain, the way the module engine applies it: each patch
    # is checked and applied in file-name order, a later patch may hold the lines an
    # earlier one wrote.
    for patch in "${setdir}"/*.patch; do
        git -C "$1" apply --check "$patch"
        git -C "$1" apply "$patch"
    done
}
patched=${work}/patched
prepare "${patched}"
python3 "${here}/entries_check.py" "${patched}" || die "the patched frameworks/base fails the L48 checks"

# Each anchor bites: taking one off a copied checkout fails the check.
python3 "${here}/marks.py" > "${work}/marks.txt"
while IFS= read -r mark; do
    [ -n "${mark}" ] || continue
    probe=${work}/probe
    rm -rf "${probe}"
    prepare "${probe}"
    python3 - "${probe}" "${mark}" <<'PY'
import sys
from pathlib import Path
root, mark = Path(sys.argv[1]), sys.argv[2]
for relative in (
    "services/core/java/com/android/server/pm/PcWaylandLaunchers.java",
    "services/core/java/com/android/server/wm/ActivityTaskManagerService.java",
    "services/core/java/com/android/server/pm/LauncherAppsService.java",
    "services/core/java/com/android/server/pm/LinuxAppEntryIdentity.java",
    "services/core/java/com/android/server/pm/LinuxAppIconSlot.java",
    "core/java/android/content/pm/LauncherActivityInfoInternal.java",
    "core/java/android/content/pm/LauncherActivityInfo.java",
):
    path = root / relative
    text = path.read_text(encoding="utf-8")
    if mark in text:
        path.write_text(text.replace(mark, "L48-GONE("), encoding="utf-8")
        break
else:
    sys.exit("the anchor is in no patched file: " + mark)
PY
    if python3 "${here}/entries_check.py" "${probe}" >/dev/null 2>&1; then
        die "the check passes without: ${mark}"
    fi
done < "${work}/marks.txt"

# A stale patch no longer applies to the pin: the same refusal the build makes.
sed 's/^     private boolean mSupportsMultiInstance;$/     private boolean mSupportsMultiInstance-RED;/' \
    "${root}/modules/linux/patches/frameworks/0001-launcher-entries-from-pcwayland-shortcuts.patch" \
    > "${work}/stale.patch"
if git -C "${base}" apply --check "${work}/stale.patch" >/dev/null 2>&1; then
    die "a stale L48 patch was accepted"
fi

# The plain-start patch is judged on its own spot of the chain (0001 applied): one
# hunk context line off the pin and the apply refuses, as the build would.
sed 's/checkTargetUser(userId, validateIncomingUser,/checkTargetUser(userId, validateIncomingUser-RED,/' \
    "${root}/modules/linux/patches/frameworks/0002-launch-the-entries-from-plain-starts.patch" \
    > "${work}/stale-0002.patch"
chain=${work}/chain
cp -a "${base}" "${chain}"
git -C "${chain}" apply "${root}/modules/linux/patches/frameworks/0001-launcher-entries-from-pcwayland-shortcuts.patch"
if git -C "${chain}" apply --check "${work}/stale-0002.patch" >/dev/null 2>&1; then
    die "a stale plain-start patch was accepted"
fi

# The entry identity rule, run for real: the class the patch adds is compiled with
# the host JDK and the harness drives it (nominal, edge, error). The launcher
# copy of a shortcut has no bitmap path, so the stamp comes from the pixels.
command -v javac >/dev/null || die "javac is missing: the identity harness cannot run"
idsrc=services/core/java/com/android/server/pm/LinuxAppEntryIdentity.java
[ -f "${patched}/${idsrc}" ] || die "the patched tree has no ${idsrc}"
mkdir -p "${work}/identity"
javac -d "${work}/identity" "${patched}/${idsrc}" "${here}/IdentityHarness.java" \
    || die "the entry identity does not compile"
java -cp "${work}/identity" com.android.server.pm.IdentityHarness \
    || die "the entry identity harness failed"

# The icon slot rule, run for real: the entry takes the icon of a slot resource of the
# publisher, the publisher fills it (L59). Compiled with the host JDK and driven.
slotsrc=services/core/java/com/android/server/pm/LinuxAppIconSlot.java
[ -f "${patched}/${slotsrc}" ] || die "the patched tree has no ${slotsrc}"
mkdir -p "${work}/slot"
javac -d "${work}/slot" "${patched}/${slotsrc}" "${here}/SlotHarness.java" \
    || die "the icon slot rule does not compile"
java -cp "${work}/slot" com.android.server.pm.SlotHarness \
    || die "the icon slot harness failed"

# The two sides agree: the key the framework reads is the key the publisher writes, the
# resources the framework names exist in the publisher, and the publisher fills them
# before it publishes (modules/linux/tests/l48/slots_cross.py).
pcpatched=${work}/pcwayland-patched
cp -a "${pcwayland}" "${pcpatched}"
for p in "${root}"/modules/linux/patches/PcWayland/*.patch; do
    git -C "${pcpatched}" apply "${p}" || die "the patch ${p##*/} no longer applies to its pin"
done
python3 "${here}/slots_cross.py" "${patched}" "${pcpatched}" \
    || die "the framework and the publisher disagree on the icon slots"

echo "l48: ok"
