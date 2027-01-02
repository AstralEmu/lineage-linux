#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L13: a Linux app starts from its Android icon, up to the container the tap asks for.
#
# Fetches the pinned PcWayland and PcTerminal checkouts (contract/interfaces.json), applies the
# patch sets of this repository in file-name order (what the ROM carries), and proves the launch
# chain in the patched sources: modules/linux/tests/l13/check.py holds the checks; this script
# runs them on the patched pins, then proves each one bites by mutating one anchor of a copy.
#
# The tap, the launcher entry and the task identity are L11's; the interface values the chain
# agrees on are the contract's; nothing here starts a container, a compositor or a device - the
# device is the M1 itself (tools/integrate.py flash, then the owner's tap).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l13-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# ---- the pins ------------------------------------------------------------------------------
read -r wayland_url wayland_pin terminal_url terminal_pin < <(python3 -I - "${root}/contract/interfaces.json" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
print(*(sources[name][key] for name in ("PcWayland", "PcTerminal") for key in ("url", "commit")))
PY
)
cache=${L13_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l13}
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
for pin in "${wayland_pin}" "${terminal_pin}"; do
    grep -Eq '^[0-9a-f]{40}$' <<< "${pin}" || die "the contract pin '${pin}' is not a commit"
done
wayland=$(fetch PcWayland "${wayland_url}" "${wayland_pin}")
terminal=$(fetch PcTerminal "${terminal_url}" "${terminal_pin}")

# ---- the patched sources -------------------------------------------------------------------
# The pins (the cache stays) plus the patch set in file-name order: what the ROM builds.
patched() { # <name> <cache checkout>: the copy with every patch applied
    local copy=${work}/$1 patch
    cp -a "$2" "${copy}"
    git -C "${copy}" checkout -q -- .
    for patch in "${root}/modules/linux/patches/$1"/*.patch; do
        git -C "${copy}" apply "${patch}" || die "$(basename "${patch}") does not apply to the pin"
    done
    printf '%s\n' "${copy}"
}
wayland=$(patched PcWayland "${wayland}")
terminal=$(patched PcTerminal "${terminal}")

# ---- the checks ----------------------------------------------------------------------------
check() { python3 -I "${here}/check_launch.py" "$1" "$2"; }
out=$(check "${wayland}" "${terminal}") || { printf '%s\n' "${out}" >&2; die "a check fails on the patched pins"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" \
    || die "unexpected summary: $(printf '%s\n' "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'
printf 'pins: PcWayland %s, PcTerminal %s\n' "${wayland_pin}" "${terminal_pin}"

# ---- the red runs ----------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
copy_of() { # <destination> <checkout>: a copy, so a mutated file never touches the tree
    rm -rf "$1"
    cp -al "$2" "$1" 2>/dev/null || { rm -rf "$1"; cp -a "$2" "$1"; }
    [ -d "$1/.git" ] || die "cannot copy $2 to $1"
}
red() { # <label> <PcWayland|PcTerminal> <expected id> <sed expression> <file>...
    local label=$1 which=$2 want=$3 expression=$4 copy out='' status=0 file
    shift 4
    copy=${work}/${label}
    if [ "${which}" = PcWayland ]; then copy_of "${copy}" "${wayland}"; else copy_of "${copy}" "${terminal}"; fi
    for file in "$@"; do
        sed -i "${expression}" "${copy}/${file}" || die "${label}: cannot mutate ${file}"
    done
    if [ "${which}" = PcWayland ]; then
        out=$(check "${copy}" "${terminal}") || status=$?
    else
        out=$(check "${wayland}" "${copy}") || status=$?
    fi
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    grep -q "^FAIL ${want} " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf '%s\n' "${out}" | grep '^FAIL' | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red: $(printf '%s\n' "${out}" | grep '^FAIL')"
    printf 'red %s: %s\n' "${label}" "${want}"
}

red no-exec PcWayland D1 '/client.exec(shortcut.app.container, argv, Launch.environment()/d' \
    src/org/lineageos/pcwayland/LaunchActivity.kt
red compositor PcWayland D2 '/if (!app.ensureCompositor()) return@withClient null/d' \
    src/org/lineageos/pcwayland/LaunchActivity.kt
red other-socket PcWayland D3 's|"WAYLAND_DISPLAY" to "/run/pc-wayland/wayland-0"|"WAYLAND_DISPLAY" to "/run/wayland-9"|' \
    core/src/org/lineageos/pcwayland/core/Launch.kt
red no-display PcWayland D4 '/launchDisplay?.let(options::setLaunchDisplayId)/d' \
    src/org/lineageos/pcwayland/WindowHub.kt
red foreign-image PcTerminal D5 's*"arm64-v8a" to "arm64"*"arm64-v8a" to "amd64"*' \
    core/src/org/lineageos/pcterminal/core/DeviceArch.kt
red no-argv PcWayland D6 '/.putExtra(EXTRA_ARGV, argv.toTypedArray())/d' \
    src/org/lineageos/pcwayland/LaunchActivity.kt
red no-own-pty PcTerminal D7 '/static void keep_pty(const char \*proc, int master, int answer)/d' \
    containerd/src/sysops_linux.c
red not-persistent PcWayland D8 '/android:persistent="true"/d' AndroidManifest.xml
red bad-start-time PcTerminal D7 's*tail += 3;*tail += 2;*' \
    containerd/src/sysops_linux.c

echo 'l13 tests passed'
