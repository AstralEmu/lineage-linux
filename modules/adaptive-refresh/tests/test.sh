#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The adaptive refresh module on the host. The service is exercised through
# command shims whose fixtures are extracts captured live on the Thor console
# 156ea02 (dumpsys display/window/power/SurfaceFlinger of 2026-12-22); the
# Settings entry logic runs on the host JVM against the platform stubs; then
# the packaging contract is checked. Run from the repository root:
# bash modules/adaptive-refresh/tests/test.sh
set -euo pipefail
module=$(cd "$(dirname "$0")/.." && pwd)
TMPDIR=${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/tmp}
mkdir -p "$TMPDIR"
export TMPDIR
work=$(mktemp -d "$TMPDIR/adaptive-refresh-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

die() { echo "FAIL: $*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }

fixtures=$module/tests/fixtures
service=$module/overlay/adaptive-refresh.sh

# --- command shims: the service must reach the same Android surfaces tests
# feed. dumpsys reads a scenario directory (the captures or a documented
# mutation), settings keeps a TSV state plus one counter row per put.
shims=$work/bin
mkdir -p "$shims"

cat > "$shims/dumpsys" <<'EOF'
#!/bin/sh
set -eu
dir=${ADAPTIVE_TEST_FIXTURES:?no fixtures directory in the test}
case $1 in
    SurfaceFlinger) file=sf.txt ;;
    *) file=$1.txt ;;
esac
cat "$dir/$file"
EOF
cat > "$shims/cmd" <<'EOF'
#!/bin/sh
if [ "$1 $2" = "shortcut get-default-launcher" ]; then
    echo "Launcher: ComponentInfo{com.android.launcher3/com.android.launcher3.uioverrides.QuickstepLauncher}"
    exit 0
fi
exit 2
EOF
state=$work/settings.tsv
: > "$state"
cat > "$shims/settings" <<'EOF'
#!/bin/sh
set -eu
state=${ADAPTIVE_TEST_SETTINGS:?no settings state in the test}
if [ "$1" = get ]; then
    value=$(awk -F '	' -v n="$2" -v k="$3" '$1 == n && $2 == k { print $3; exit }' "$state")
    printf '%s
' "${value:-null}"
else
    printf '%s	%s	%s
' "$2" "$3" "$4" >> "$state"
    printf 'put\t%s\t%s\n' "$2" "$3" >> "$state.counts"
fi
EOF
: > "$work/settings.counts"
export ADAPTIVE_TEST_SETTINGS=$state
export PATH="$shims:$PATH"
chmod +x "$shims"/*

tick() { # <fixture dir> [extra env assignments before the call]
    sh "$service" tick 2>>"$work/err" >"$work/out"
}
puts() { wc -l < "$state.counts"; }
key_puts() { awk -F '\t' -v n="$1" -v k="$2" '$2 == n && $3 == k' "$state.counts" | wc -l; }
read_setting() { awk -F '	' -v n="$1" -v k="$2" '$1 == n && $2 == k { v=$3 } END { print v + 0 }' "$state"; }

# the fixture values, stated from the capture: both panels share the 60 and 120
# Hz hardware modes, the mode list being read from the panel at every run.
low=60
high=120

scenario() { # <name> prints its new fixture directory, copied from the capture
    d=$work/fix-$1
    mkdir -p "$d"
    cp "$fixtures"/*.txt "$d/"
    echo "$d"
}

reset() { : > "$state"; : > "$state.counts"; }

base=$(scenario base)

# 1. the live capture (one app focused on the bottom panel, 0.00 Hz Normal):
# bounds span the whole runtime range of the panels
reset
ADAPTIVE_TEST_FIXTURES=$base tick
[ "$(read_setting system peak_refresh_rate)" = "$high" ] || die "wide run peak"
[ "$(read_setting system min_refresh_rate)" = "$low" ] || die "wide run min"

# 2. the same tick written twice applies nothing the second time
[ "$(puts)" = 2 ] || die "wide run wrote two bounds"
ADAPTIVE_TEST_FIXTURES=$base tick
[ "$(puts)" = 2 ] || die "an unchanged target was rewritten"

# 3. only the launcher holds a focus: idle, the lowest common rate pinned
idle=$(scenario idle)
sed -i '/pcterminal/d' "$idle/window.txt"
reset
ADAPTIVE_TEST_FIXTURES=$idle tick
[ "$(read_setting system peak_refresh_rate)" = "$low" ] || die "idle peak"
[ "$(read_setting system min_refresh_rate)" = "$low" ] || die "idle min"

# 4. an app asking for the top rate (the captured line format, the package and
# its vote documented as mutated): the top rate is pinned
game=$(scenario game)
sed -i 's/org.lineageos.pcterminal/com.foogame.emu/g' "$game/window.txt" "$game/sf.txt"
sed -i 's/{0.00 Hz FrameRateCompatibility::Default FrameRateCategory::Normal}/{120.00001 Hz FrameRateCompatibility::Default FrameRateCategory::NoPreference}/' "$game/sf.txt"
reset
ADAPTIVE_TEST_FIXTURES=$game tick
[ "$(read_setting system peak_refresh_rate)" = "$high" ] || die "game peak"
[ "$(read_setting system min_refresh_rate)" = "$high" ] || die "game min"

# 5. the screen asleep: no decision is taken, nothing is written
asleep=$(scenario asleep)
sed -i 's/mWakefulness=Awake/mWakefulness=Asleep/' "$asleep/power.txt"
sed -i 's/^mWakefulness=1$/mWakefulness=0/' "$asleep/power.txt"
reset
ADAPTIVE_TEST_FIXTURES=$asleep tick
[ "$(puts)" = 0 ] || die "an asleep device was written"
has "$work/err" 'asleep' 'asleep is logged'

# 6. a fixed rate from the settings entry overrides the app logic
reset
sh "$shims/settings" put system adaptive_refresh_mode "$low"
ADAPTIVE_TEST_FIXTURES=$game tick
[ "$(read_setting system peak_refresh_rate)" = "$low" ] || die "fixed peak"
[ "$(read_setting system min_refresh_rate)" = "$low" ] || die "fixed min"
has "$work/err" 'fixed' 'the override is logged'

# 7. a rate no panel lists is refused with a log line, bounds stay wide
reset
sh "$shims/settings" put system adaptive_refresh_mode 90
ADAPTIVE_TEST_FIXTURES=$base tick
[ "$(read_setting system peak_refresh_rate)" = "$high" ] || die "unsupported fixed peak"
[ "$(read_setting system min_refresh_rate)" = "$low" ] || die "unsupported fixed min"
has "$work/err" 'does not support' 'an unsupported fixed rate is refused'

# 8. a value that is neither auto nor a rate is refused the same way
reset
sh "$shims/settings" put system adaptive_refresh_mode banana
ADAPTIVE_TEST_FIXTURES=$base tick
[ "$(read_setting system peak_refresh_rate)" = "$high" ] || die "garbage fixed peak"
lacks "$work/err" 'banana' 'the mode key value is not echoed'

# 9. panels whose common rates differ from the top panel: the fixed and the
# game decisions are taken from the runtime list, never from 60/120
dual=$(scenario dual)
sed -i '1s/fps=120.00001, vsync=120.00001/fps=90.0, vsync=90.0/' "$dual/display.txt"
reset
ADAPTIVE_TEST_FIXTURES=$dual tick
[ "$(read_setting system peak_refresh_rate)" = "$low" ] || die "narrow common peak"
[ "$(read_setting system min_refresh_rate)" = "$low" ] || die "narrow common min"
sh "$shims/settings" put system adaptive_refresh_mode 120
ADAPTIVE_TEST_FIXTURES=$dual tick
[ "$(read_setting system peak_refresh_rate)" = "$low" ] || die "a 120 pin on a 90 Hz panel"
has "$work/err" 'does not support' 'the runtime rate list refused the pin'

# 10. the first-boot seed is its own subcommand: the conf value is written once
# and recorded, a key that already carries a choice is respected, and a bad
# option is refused without writing anything
conf=$work/options.conf
export ADAPTIVE_CONF=$conf
seed() { sh "$service" seed; }

reset
printf 'mode=120\n' > "$conf"
seed
[ "$(read_setting system adaptive_refresh_mode)" = 120 ] || die "the seed did not write the mode key"
[ "$(read_setting global adaptive_refresh_seed)" = 1 ] || die "the seed did not record itself"
[ "$(key_puts system adaptive_refresh_mode)" = 1 ] || die "the seed wrote nothing but the key"
seed
[ "$(key_puts system adaptive_refresh_mode)" = 1 ] || die "the seed ran again"

# a mode key that already carries a choice is respected even without a record
reset
sh "$shims/settings" put system adaptive_refresh_mode 60
seed
[ "$(read_setting system adaptive_refresh_mode)" = 60 ] || die "the seed overwrote a choice"
[ "$(read_setting global adaptive_refresh_seed)" = 1 ] || die "the seed did not record a kept choice"
has "$work/err" 'carries a choice' 'a kept choice is logged'

# a bad option is refused without writing anything
reset
printf 'mode=banana\n' > "$conf"
: > "$work/settings.counts"
if seed; then die "a bad seed value was accepted"; fi
[ "$(key_puts system adaptive_refresh_mode)" = 0 ] || die "a bad seed value was written"
[ "$(read_setting global adaptive_refresh_seed)" = 0 ] || die "a bad seed value was recorded"
has "$work/err" 'mode value' 'a bad seed value is logged'

# an unset option is skipped with a log line, not a failure, not a record
reset
printf 'timeout=1\n' > "$conf"
seed
[ "$(key_puts system adaptive_refresh_mode)" = 0 ] || die "an unset option was written"
has "$work/err" 'no mode' 'an unset option is logged'


# 11. the decision keys of the service are named once, in the script itself
has "$service" 'adaptive_refresh_mode' 'the mode key'
has "$service" 'peak_refresh_rate' 'the bounds keys'
has "$service" 'min_refresh_rate' 'the bounds keys'
grep -E '^(PEAK_KEY|MIN_KEY|KEY)=' "$service"

# --- the modal Smooth Display dialog of Settings > Display ---------------
# Owner order on L41 (2026-12-30, newest): the separate picker screen is gone.
# The existing Smooth Display switch of Settings > Display (peak_refresh_rate,
# "Affichage fluide") is patched into a platform modal single-choice dialog
# writing the key the service honours; the supported rates come from the
# display, never by name.
d=$module/overlay
has "$d/Android.bp" 'name: "adaptive-refresh-service"' 'service Android.bp'
has "$d/Android.bp" 'init_rc: ["adaptive-refresh.rc"]' 'service Android.bp'
has "$d/product.mk" 'adaptive-refresh-service' 'product fragment'
lacks "$d/product.mk" 'adaptive-refresh-settings' 'product fragment (the entry app is gone)'
has "$d/product.mk" 'options.conf' 'product fragment'
lacks "$module/overlay/product.mk" "\\\$(" 'product.mk (make variables are expanded, not escaped)'
has "$d/adaptive-refresh.rc" 'service adaptive-refresh' 'service rc'
has "$d/adaptive-refresh.rc" 'user shell' 'service rc'
has "$d/adaptive-refresh.rc" 'on property:sys.boot_completed=1' 'service rc'
lacks "$d/adaptive-refresh.rc" 'oneshot' 'service rc'
has "$d/adaptive-refresh.sh" 'ADAPTIVE_CONF:-/system_ext/etc/adaptive-refresh/options.conf' 'service conf path'
has "$d/adaptive-refresh.sh" 'dumpsys display' 'service runtime mode list'
has "$d/adaptive-refresh.sh" 'supported modes' 'service runtime mode list'
has "$d/adaptive-refresh.sh" 'Display.getSupportedModes equivalent' 'service runtime mode list comment'

# The entry app tree is gone with it. Its JVM harness files (tests/stubs,
# tests/PolicyTest.java) stay pending the owner: deleting a test path was
# refused by no_test_deletion.py (reported on the ticket).
[ ! -e "$d/entry" ] || die 'the entry app tree was not removed'

p=$module/patches/Settings/0001-smooth-display-single-choice-dialog.patch
[ -f "$p" ] || die "the Settings patch is missing: $p"
has "$p" 'ListPreference' 'the platform modal single-choice dialog'
has "$p" 'settings:controller="com.android.settings.display.AdaptiveRefreshRatePreferenceController"' 'the dialog controller is wired in display_settings.xml'
has "$p" 'adaptive_refresh_mode' 'the key the service honours'
# The Settings catalyst screen binds its own switch to the same key: left in place
# it casts the list to a switch and the Display page crashes when opened.
has "$p" '-                    +PeakRefreshRateSwitchPreference()' 'the catalyst screen no longer binds the upstream switch'
has "$p" 'getSupportedModes' 'the runtime rate list of the panel'
has "$p" 'smooth_display_auto' 'the localized automatic label'
has "$p" 'Automatique' 'the French automatic label'
lacks "$p" 'LinearLayout' 'no hand-made layout'
lacks "$p" 'RadioButton' 'the platform dialog draws the radio rows'
# The options come from the display modes: no rate named in the added lines
# (the service refuses a rate no panel lists, so the dialog must list none).
if grep -qE '^\+.*(60Hz|120Hz|60 Hz|120 Hz|"60"|"120")' "$p"; then
    die 'the dialog names a rate: the options must come from the display modes'
fi
# The artifact is English-only (the owner mandate): the French value rides as
# ASCII words, and no upstream context line (accented) rides in the artifact.
if python3 -c 'import sys; sys.exit(0 if all(b < 128 for line in open(sys.argv[1], "rb") for b in line) else 1)' "$p"; then :; else
    die 'the Settings patch carries non-ASCII bytes'
fi

# The contract pins the Settings project the patch is written against.
root=$(cd "$module/../.." && pwd)
contract=$root/contract/interfaces.json
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sources"]["Settings"]["commit"])' "$contract") \
    || die 'no Settings source pinned in the contract'
has "$contract" 'android_packages_apps_Settings' 'the pinned Settings project'
[ -f "$module/manifest.xml" ] || die 'the module local manifest is missing'
has "$module/manifest.xml" 'android_packages_apps_Settings' 'the local manifest pins Settings'

# With a synced tree on the host (LINUX_TREE=/path/to/tree), the patch applies
# at the pinned commit, read from the contract.
tree=${LINUX_TREE:-}
set=$tree/packages/apps/Settings
if [ -n "$tree" ] && [ -e "$set/.git" ]; then
    head=$(git -C "$set" rev-parse HEAD)
    [ "$head" = "$pin" ] || die "the synced Settings is not at its pin: $head"
    if git -C "$set" apply --check "$p"; then :; else
        die 'the Settings patch no longer applies to the synced tree at its pin'
    fi
fi

echo "adaptive refresh tests passed"
