#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L65: no empty LinuxApps slot reaches a launcher.
#
# A launcher lists the launcher activities PcWayland publishes (any launcher,
# no launcher change): the holder aliases (LinuxApps1..39) are the shortcut
# slots. With the manifest shipping them enabled, every alias no shortcut used
# showed as a plain "Linux apps" icon with no app behind it (L65: 39 empty
# entries). The patch set ships the aliases disabled in the manifest and the
# sync walks every holder: a slot a shortcut sits on is enabled, an empty one
# is disabled; findHosts reads them with MATCH_DISABLED_COMPONENTS, so an off
# holder stays a reachable host and gets its slot back when an app owns it
# again.
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module
# patch set in file-name order and checks the patched sources:
# modules/linux/tests/l65/alias_slots.py holds the checks; this script proves each
# one bites by taking one anchor off a copied checkout. Nothing here starts a
# compositor, a container or a device, and no launcher is touched.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l65-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r pc_url pc_pin < <(python3 -I - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${pc_pin}" || die "the PcWayland pin is not a commit"
cache=${L65_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l65}
checkout=${cache}/PcWayland
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "${pc_url}" "${pc_pin}"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "${pc_pin}" ] \
    || die "${checkout} is not at the pin ${pc_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] \
    || die "${checkout}: the pin checkout is modified"

setdir=${root}/modules/linux/patches/PcWayland
set -- "${setdir}"/*.patch
[ -f "$1" ] || die "the PcWayland patch set is empty"

prepare() { # <dest>: a pristine copy of the pin with the patch set applied
    local dest=$1 patch
    rm -rf "${dest}"
    cp -a "${checkout}" "${dest}"
    for patch in "${setdir}"/*.patch; do
        git -C "${dest}" apply "${patch}" \
            || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

patched=${work}/patched
prepare "${patched}"
out=$(python3 -I "${here}/alias_slots.py" "${patched}") \
    || { printf "%s\n" "${out}" >&2; die "a check fails on the patched pin"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" \
    || die "unexpected summary: $(printf "%s\n" "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'

# Nothing here compiles Kotlin, so at least the class of the patched file must still hold its
# companion: a brace too many closes it early and the ROM build fails hours in.
python3 -I - "${patched}/src/org/lineageos/pcwayland/ShortcutSync.kt" <<'PY' || die "ShortcutSync.kt: the class is closed early or left open"
import re, sys
code = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"', '', open(sys.argv[1], encoding="utf-8").read(), flags=re.S)
depth = 0
for token in re.findall(r"[{}]|\bcompanion object\b", code):
    if token == "companion object":
        sys.exit(0 if depth == 1 and code.count("{") == code.count("}") else 1)
    depth += 1 if token == "{" else -1
sys.exit(1)
PY
printf 'pins: PcWayland %s\n' "${pc_pin}"

# ---- the red runs --------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must
# go red, alone.
copy_of() { # <destination> <checkout>: a copy, so a mutated file never touches the run copy
    rm -rf "$1"
    cp -a "$2" "$1"
    [ -d "$1/.git" ] || die "cannot copy $2 to $1"
}
red() { # <label> <expected id> <sed expression> <file>
    local label=$1 want=$2 expression=$3 file copy out="" status=0
    shift 3
    copy=${work}/${label}
    copy_of "${copy}" "${patched}"
    for file in "$@"; do
        [ -f "${copy}/${file}" ] || die "${label}: no such file: ${file}"
        sed -i "${expression}" "${copy}/${file}" \
            || die "${label}: cannot mutate ${file}"
    done
    out=$(python3 -I "${here}/alias_slots.py" "${copy}") || status=$?
    [ "${status}" -ne 0 ] \
        || die "${label}: every check still passes without the anchor"
    grep -q "^FAIL ${want} " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf "%s\n" "${out}" | grep "^FAIL" | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red: $(printf "%s\n" "${out}" | grep "^FAIL")"
    printf 'red %s: %s\n' "${label}" "${want}"
}

red no-walk A '/^        for (i in hosts.indices) {$/d' \
    src/org/lineageos/pcwayland/ShortcutSync.kt
red capacity-mismatch C 's/PackageManager.MATCH_DISABLED_COMPONENTS/0/' \
    src/org/lineageos/pcwayland/ShortcutSync.kt
red slots-enabled B '/android:targetActivity=".AppsActivity" android:enabled="false"/s/ android:enabled="false"//' \
    AndroidManifest.xml
red slot-count B '/android:name=".LinuxApps1"/,/\/activity-alias>/d' \
    AndroidManifest.xml
red fallback-hidden D 's/android:name=".AppsActivity"/android:name=".AppsActivity" android:enabled="false"/' \
    AndroidManifest.xml
red readme-stale E '/aliases disabled/d' \
    README.md
red envelope F '/^}$/s/$/ /' \
    src/org/lineageos/pcwayland/ShortcutSync.kt

echo 'l65 tests passed'
