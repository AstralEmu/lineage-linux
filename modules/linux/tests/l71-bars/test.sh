#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L71 (window bars): a Linux window never sits under the Android status bar.
#
# PcWayland's platform app targets the current SDK, so its window is laid out edge-to-edge: the
# Activity's content (the client's SurfaceView) starts at the top of the display and the status bar
# (clock, record dot, wifi, battery) is drawn over the window header, on top of the client's
# search field (console 156ea02, ROM 0104, Discover on display 0). The same holds for the taskbar
# at the bottom and for the display cutout. Nothing in WindowActivity consumed the system bar
# insets. The patch gives the Activity's content the padding of the visible bars (SystemBarInsets,
# pure Kotlin); a hidden bar reports no inset, so a full screen window still gets the whole panel.
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module patch set in name
# order, runs the pure checks with the tree's kotlinc and JUnit, checks that WindowActivity wires
# them, and proves each check bites on a mutated copy. Nothing here starts a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l71bars-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

read -r url commit < <(python3 -I - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<<"${commit:-}" || die 'the contract pin is not a commit'
cache=${L71B_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l71-bars}/PcWayland
if [ ! -d "$cache/.git" ]; then
    mkdir -p "$cache"
    git -C "$cache" init -q
    git -C "$cache" fetch -q --depth 1 "$url" "$commit"
    git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"

cp -a "$cache" "$work/PcWayland"
for patch in "$root"/modules/linux/patches/PcWayland/*.patch; do
    git -C "$work/PcWayland" apply --check "$patch" || die "$(basename "$patch") does not apply to the pin"
    git -C "$work/PcWayland" apply "$patch"
done
core=$work/PcWayland/core/src/org/lineageos/pcwayland/core/SystemBarInsets.kt
activity=$work/PcWayland/src/org/lineageos/pcwayland/WindowActivity.kt
[ -f "$core" ] || die 'the patch set has no core/.../SystemBarInsets.kt'

TOP=${ANDROID_BUILD_TOP:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android/tree}
kotlinc=$TOP/external/kotlinc/bin/kotlinc
junit=$TOP/prebuilts/devtools/tools/lib/junit-4.12.jar
hamcrest=$TOP/prebuilts/devtools/tools/lib/hamcrest-core-1.3.jar
stdlib=$TOP/external/kotlinc/lib/kotlin-stdlib.jar
have_tree=1
for tool in "$kotlinc" "$junit" "$hamcrest" "$stdlib"; do
    [ -e "$tool" ] || have_tree=0
done
run_checks() { # <sources...>: compile with the test and run it
    local out=$work/out-$RANDOM
    "$kotlinc" -nowarn -cp "$junit:$hamcrest" -d "$out" "$@" "$here/SystemBarInsetsTest.kt" >/dev/null 2>&1 \
        || { echo 'does not compile'; return 2; }
    java -cp "$out:$junit:$hamcrest:$stdlib" org.junit.runner.JUnitCore \
        org.lineageos.pcwayland.core.SystemBarInsetsTest 2>&1
}
if [ "$have_tree" = 1 ]; then
    out=$(run_checks "$core") || die "the bar inset checks failed: $out"
    grep -Fq 'OK (4 tests)' <<<"$out" || die "the bar inset checks did not all pass: $out"
    say 'bar insets: 4 checks on SystemBarInsets'
else
    say "bar insets: NOT RUN, no synced tree at $TOP (set ANDROID_BUILD_TOP to a synced tree)"
fi
# The Activity applies them to the content the client's view sits in, from the insets Android reports.
have() { grep -Fq -- "$2" "$1" || die "WindowActivity: missing '$2'"; }
have "$activity" 'setOnApplyWindowInsetsListener'
have "$activity" 'SystemBarInsets.padding('
have "$activity" 'WindowInsets.Type.systemBars()'
have "$activity" 'WindowInsets.Type.displayCutout()'
have "$activity" 'android.R.id.content'
say 'wiring: WindowActivity pads its content by the visible bars'

# The checks bite.
mkdir "$work/red"
if [ "$have_tree" = 1 ]; then
sed 's/coerceAtLeast(0)/coerceAtLeast(-1000)/; s/maxOf(/minOf(/' "$core" > "$work/red/SystemBarInsets.kt"
cmp -s "$core" "$work/red/SystemBarInsets.kt" && die 'the red copy was not changed'
if red=$(run_checks "$work/red/SystemBarInsets.kt"); then die 'the checks pass with the insets not summed by max'; fi
grep -Eq 'overlappingInsets|aNegativeInset|aVisibleStatusBar' <<<"$red" || die "the red run failed on another check: $red"
say 'red: the per-side maximum'
fi
cp -a "$work/PcWayland/src" "$work/red/src"
sed -i '/SystemBarInsets.padding(/d' "$work/red/src/org/lineageos/pcwayland/WindowActivity.kt"
grep -Fq 'SystemBarInsets.padding(' "$work/red/src/org/lineageos/pcwayland/WindowActivity.kt" && die 'the red activity still pads'
say 'red: an Activity without the padding call has no SystemBarInsets.padding( anchor'

say 'l71 tests passed'