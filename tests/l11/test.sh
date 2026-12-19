#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L11: one launcher icon and one task per Linux app, its lifecycle and the clipboard shared with
# Android.
#
# Fetches the pinned PcWayland and Launcher3 checkouts (contract/interfaces.json) and checks the
# facts the two apps must agree on: the launcher entry of every Linux app, the task identity of
# its window, the close path and the clipboard. tests/l11/check.py holds the checks; this script
# runs them on the pins, then proves each one bites by mutating one anchor of a hard-linked copy.
#
# Nothing here starts a container, a compositor or a device; a device is proven by L13.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l11-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# The pins, and one checkout per project in the cache (like tools/check_contract.py's upstream mode).
read -r wayland_url wayland_pin launcher_url launcher_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
print(*(sources[name][key] for name in ("PcWayland", "Launcher3") for key in ("url", "commit")))
PY
)
cache=${L11_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l11}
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
for pin in "${wayland_pin}" "${launcher_pin}"; do
    printf '%s' "${pin}" | grep -Eq '^[0-9a-f]{40}$' || die "the contract pin '${pin}' is not a commit"
done
wayland=$(fetch PcWayland "${wayland_url}" "${wayland_pin}")
launcher=$(fetch Launcher3 "${launcher_url}" "${launcher_pin}")

check() { python3 -I "${here}/check.py" "$1" "$2"; }

# ---- the pins --------------------------------------------------------------------------------
out=$(check "${wayland}" "${launcher}") || { printf '%s\n' "${out}" >&2; die "a check fails on the pins"; }
printf '%s\n' "${out}" | grep -Eq '^[0-9]+ checks, 0 failed$' \
    || die "unexpected summary: $(printf '%s\n' "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'
printf 'pins: PcWayland %s, Launcher3 %s\n' "${wayland_pin}" "${launcher_pin}"

# ---- the red runs ----------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
copy_of() { # <destination> <checkout>: a copy, so a mutated file never touches the cache
    # Hard links where the cache and the work directory share a file system, a plain copy otherwise;
    # a half-made hard-linked tree is removed first, or cp -a would copy into it.
    rm -rf "$1"
    cp -al "$2" "$1" 2>/dev/null || { rm -rf "$1"; cp -a "$2" "$1"; }
    [ -d "$1/.git" ] || die "cannot copy $2 to $1"
}
red() { # <label> <PcWayland|Launcher3> <expected id> <sed expression> <file>...
    local label=$1 which=$2 want=$3 expression=$4 copy out= status=0 file
    shift 4
    copy=${work}/${label}
    if [ "${which}" = PcWayland ]; then copy_of "${copy}" "${wayland}"; else copy_of "${copy}" "${launcher}"; fi
    for file in "$*"; do
        sed -i "${expression}" "${copy}/${file}" || die "${label}: cannot mutate ${file}"
    done
    if [ "${which}" = PcWayland ]; then
        out=$(check "${copy}" "${launcher}") || status=$?
    else
        out=$(check "${wayland}" "${copy}") || status=$?
    fi
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    printf '%s\n' "${out}" | grep -q "^FAIL ${want} " \
        || die "${label}: ${want} did not go red: $(printf '%s\n' "${out}" | grep '^FAIL' | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red: $(printf '%s\n' "${out}" | grep '^FAIL')"
    printf 'red %s: %s\n' "${label}" "${want}"
}

red no-removal PcWayland A2 \
    '/if (plan.remove.isNotEmpty()) shortcuts.disableShortcuts/d' \
    src/org/lineageos/pcwayland/ShortcutSync.kt
red one-host PcWayland A3 's/shortcuts.maxShortcutCountPerActivity/1/' \
    src/org/lineageos/pcwayland/ShortcutSync.kt
red no-reload Launcher3 A6 '/LinuxApps.reload(mContext, mIconCache, mBgAllAppsList, user)/d' \
    src/com/android/launcher3/model/LoaderTask.java
red other-keyword Launcher3 B1 's/EXTRA_KEYWORDS = "keywords"/EXTRA_KEYWORDS = "keyword"/' \
    src/com/android/launcher3/model/LinuxApps.kt
red other-task-prefix PcWayland B2 's/"org.lineageos.pcwayland.app:"/"org.lineageos.pcwayland.window:"/' \
    src/org/lineageos/pcwayland/WindowHub.kt
red no-finish PcWayland B4 '/record.activity?.finishByClient()/d' \
    src/org/lineageos/pcwayland/WindowHub.kt
red clip-loop PcWayland C2 \
    's/if (description.extras?.getBoolean(FROM_LINUX) == true) return/if (false) return/' \
    src/org/lineageos/pcwayland/ClipboardSync.kt
red exported-pictures PcWayland C3 's/android:exported="false"/android:exported="true"/' \
    AndroidManifest.xml

echo 'l11 tests passed'
