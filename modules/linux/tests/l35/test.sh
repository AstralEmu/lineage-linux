#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L35: every Linux-app launcher slot is hidden until a Linux app owns it; a used slot keeps its
# own name and icon (modules/linux/patches/PcWayland, the app README "Launcher entries").
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module patch set in
# file-name order and checks the slot contract: modules/linux/tests/l35/slots.py holds the
# checks; this script proves each one bites by mutating one anchor of a copied checkout.
#
# Nothing here starts a container, a compositor or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l35-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r wayland_url wayland_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${wayland_pin}" || die "the contract pin '${wayland_pin}' is not a commit"
cache=${L35_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l35}
checkout=${cache}/PcWayland
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "${wayland_url}" "${wayland_pin}"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "${wayland_pin}" ] || die "${checkout} is not at the pin ${wayland_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] || die "${checkout}: the pin checkout is modified"

prepare() { # <destination>: the pin with the module patch set applied
    local dest=$1 patch
    rm -rf "${dest}"
    cp -a "${checkout}" "${dest}"
    for patch in "${root}"/modules/linux/patches/PcWayland/*.patch; do
        git -C "${dest}" apply "${patch}" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}
check() { python3 -I "${here}/slots.py" "$1"; }

# ---- the patched pin --------------------------------------------------------------------------
prepare "${work}/patched"
out=$(check "${work}/patched") || { printf '%s\n' "${out}" >&2; die "a check fails on the patched pin"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" || die "unexpected summary: $(printf '%s\n' "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'
printf 'pins: PcWayland %s\n' "${wayland_pin}"

# ---- the red runs ------------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
red() { # <label> <expected id> <sed expression> <file>
    local label=$1 want=$2 expression=$3 file=$4 copy out="" status=0
    copy=${work}/${label}
    prepare "${copy}"
    sed -i "${expression}" "${copy}/${file}" || die "${label}: cannot mutate ${file}"
    out=$(check "${copy}") || status=$?
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    grep -q "^FAIL ${want} " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf '%s\n' "${out}" | grep '^FAIL' | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red: $(printf '%s\n' "${out}" | grep '^FAIL')"
    printf 'red %s: %s\n' "${label}" "${want}"
}
red no-disabled-look S1 's/PackageManager.MATCH_DISABLED_COMPONENTS/0/' src/org/lineageos/pcwayland/ShortcutSync.kt
red no-off S2 '/COMPONENT_ENABLED_STATE_DISABLED/d' src/org/lineageos/pcwayland/ShortcutSync.kt
red apps-own-slot S3 '/if (host == APPS_ACTIVITY) continue/d' src/org/lineageos/pcwayland/ShortcutSync.kt
red no-sync S4 '/^        syncHosts(hosts, groups)$/d' src/org/lineageos/pcwayland/ShortcutSync.kt
red no-kept-on S5 '/^                else PackageManager.COMPONENT_ENABLED_STATE_ENABLED$/d' src/org/lineageos/pcwayland/ShortcutSync.kt
red alien-label S5 '/setShortLabel(shortcut.label)/d' src/org/lineageos/pcwayland/ShortcutSync.kt

printf '%s\n' "l35 tests passed"
