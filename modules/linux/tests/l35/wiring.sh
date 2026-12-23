#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L35: the wiring that gives every Linux app launcher entry its own app name and icon: the
# contract pins the PC Launcher3 fork at packages/apps/Launcher3 (it hides the holder slots and
# lists each published shortcut as an app), the local manifest removes the tree's launcher first,
# and the pins carry the per-app labels and icons.
#
# Fetches the pinned PcWayland and Launcher3 (contract/interfaces.json) and checks the wiring
# plus the per-entry facts: modules/linux/tests/l35/wiring_check.py holds the checks; this script runs
# them and proves each one bites by mutating one anchor of a copied file or checkout.
#
# Nothing here starts a container, a compositor or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l35-wiring.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r wayland_url wayland_pin launcher_url launcher_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
print(*(sources[name][key] for name in ("PcWayland", "Launcher3") for key in ("url", "commit")))
PY
)
for pin in "${wayland_pin}" "${launcher_pin}"; do
    grep -Eq '^[0-9a-f]{40}$' <<< "${pin}" || die "the contract pin '${pin}' is not a commit"
done
cache=${L35_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l35}
fetch() { # <name> <url> <pin>: the checkout, at its pin
    local checkout=${cache}/$1 pin=$3
    if [ ! -d "${checkout}/.git" ]; then
        mkdir -p "${checkout}"
        git -C "${checkout}" init -q
        git -C "${checkout}" fetch -q --depth 1 "$2" "${pin}"
        git -C "${checkout}" checkout -q FETCH_HEAD
    fi
    [ "$(git -C "${checkout}" rev-parse HEAD)" = "${pin}" ] || die "${checkout} is not at the pin ${pin}"
    printf '%s\n' "${checkout}"
}
wayland=$(fetch PcWayland "${wayland_url}" "${wayland_pin}")
launcher=$(fetch Launcher3 "${launcher_url}" "${launcher_pin}")

contract=${root}/contract/interfaces.json
manifest=${root}/modules/linux/manifest.xml
check() { python3 -I "${here}/wiring_check.py" "$1" "$2" --contract "${3:-${contract}}" --manifest "${4:-${manifest}}"; }

# ---- the pins and the wiring ------------------------------------------------------------------
out=$(check "${wayland}" "${launcher}") \
    || { printf '%s\n' "${out}" >&2; die "a check fails on the pins or the wiring"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" \
    || die "unexpected summary: $(printf '%s\n' "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'
printf 'pins: PcWayland %s, Launcher3 %s\n' "${wayland_pin}" "${launcher_pin}"

# ---- the red runs ------------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
copy_of() {
    rm -rf "$1"
    cp -al "$2" "$1" 2>/dev/null || { rm -rf "$1"; cp -a "$2" "$1"; }
    [ -d "$1/.git" ] || die "cannot copy $2 to $1"
}
red() { # <label> <PcWayland|Launcher3> <expected id> <sed expression> <file>...
    local label=$1 which=$2 want=$3 expression=$4 copy out='' status=0 file
    shift 4
    copy=${work}/${label}
    if [ "${which}" = PcWayland ]; then copy_of "${copy}" "${wayland}"; else copy_of "${copy}" "${launcher}"; fi
    for file in "$@"; do
        sed -i "${expression}" "${copy}/${file}" || die "${label}: cannot mutate ${file}"
    done
    if [ "${which}" = PcWayland ]; then
        out=$(check "${copy}" "${launcher}") || status=$?
    else
        out=$(check "${wayland}" "${copy}") || status=$?
    fi
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    grep -q "^FAIL ${want} " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf '%s\n' "${out}" | grep '^FAIL' | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red"
    printf 'red %s: %s\n' "${label}" "${want}"
}
red_file() { # <label> <expected id> <sed expression> <contract|manifest>
    local label=$1 want=$2 expression=$3 which=$4 copy out='' status=0 source_file
    mkdir -p "${work}/${label}"
    if [ "${which}" = --contract ]; then
        source_file=${contract}
        copy=${work}/${label}/interfaces.json
    else
        source_file=${manifest}
        copy=${work}/${label}/manifest.xml
    fi
    cp -a "${source_file}" "${copy}"
    sed -i "${expression}" "${copy}" || die "${label}: cannot mutate ${which}"
    if [ "${which}" = --contract ]; then
        out=$(check "${wayland}" "${launcher}" "${copy}" "") || status=$?
    else
        out=$(check "${wayland}" "${launcher}" "" "${copy}") || status=$?
    fi
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    grep -q "^FAIL ${want} " <<< "${out}" || die "${label}: ${want} did not go red"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red"
    printf 'red %s: %s\n' "${label}" "${want}"
}

red_file w1-source W1 's/^        "Launcher3",\?$/        "Launcher3x",/' --contract
red_file w2-project W2 '/<project name="mateusseiboth[/]android_packages_apps_Launcher3"/d' --manifest
red_file w2-remove W2 '/name="LineageOS[/]android_packages_apps_Launcher3"/d' --manifest
red_file w3-model W3 's/"present": true/"present": false/' --contract
red n1-label PcWayland N1 's/[.]setShortLabel(shortcut[.]label)/.setShortLabel(mutated)/' src/org/lineageos/pcwayland/ShortcutSync.kt
red n2-name PcWayland N2 's/return app[.]name + flatpakMark + containerMark/return mutated/' core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt
red n3-icon PcWayland N3 '/[.]setIcon(catalog[.]iconFor(shortcut))/d' src/org/lineageos/pcwayland/ShortcutSync.kt
red n4-size PcWayland N4 's/private const val SVG_SIZE = 192/private const val SVG_SIZE = 8/' src/org/lineageos/pcwayland/AppCatalog.kt
red n5-hide Launcher3 N5 '/apps[.]removePackage(PACKAGE, user)/d' src/com/android/launcher3/model/LinuxApps.kt

echo 'l35 wiring passed'
