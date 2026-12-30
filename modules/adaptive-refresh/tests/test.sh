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

# --- the Settings entry logic on the host JVM -------------------------
command -v javac >/dev/null || die "a JDK (javac) is required for the entry tests"
readarray -t sources < <(find "$module/overlay/entry/src" "$module/tests" -name '*.java')
javac -Xlint:all -Werror -d "$work" "${sources[@]}"
java -cp "$work" org.lineageos.refresh.entry.PolicyTest

# --- the packaging contract -------------------------------------------
d=$module/overlay
has "$d/Android.bp" 'name: "adaptive-refresh-service"' 'service Android.bp'
has "$d/Android.bp" 'init_rc: ["adaptive-refresh.rc"]' 'service Android.bp'
has "$d/product.mk" 'adaptive-refresh-service' 'product fragment'
has "$d/product.mk" 'adaptive-refresh-settings' 'product fragment'
has "$d/product.mk" 'options.conf' 'product fragment'
has "$d/adaptive-refresh.rc" 'service adaptive-refresh' 'service rc'
has "$d/adaptive-refresh.rc" 'user shell' 'service rc'
has "$d/adaptive-refresh.rc" 'on property:sys.boot_completed=1' 'service rc'
# An escaped make variable reaches the copy list literally: the destination becomes
# \system_ext and Soong refuses its variables file (ROM run 52054263069).
lacks "$module/overlay/product.mk" "\\\$(" 'product.mk (make variables are expanded, not escaped)'
lacks "$d/adaptive-refresh.rc" 'oneshot' 'service rc'
has "$d/adaptive-refresh.sh" 'ADAPTIVE_CONF:-/system_ext/etc/adaptive-refresh/options.conf' 'service conf path'
has "$d/adaptive-refresh.sh" 'dumpsys display' 'service runtime mode list'
has "$d/adaptive-refresh.sh" 'supported modes' 'service runtime mode list'
has "$d/adaptive-refresh.sh" 'Display.getSupportedModes equivalent' 'service runtime mode list comment'
has "$d/entry/Android.bp" 'name: "adaptive-refresh-settings"' 'entry Android.bp'
# aapt2 generates R in the manifest package: it must be the package of the sources
# that name R unqualified (ROM run: "package R does not exist").
package=$(sed -n 's/.*package="\([^"]*\)".*/\1/p' "$module/overlay/entry/AndroidManifest.xml")
for source in "$module"/overlay/entry/src/org/lineageos/refresh/entry/*.java; do
    grep -Fxq "package $package;" "$source" || die "entry: $source is not in the manifest package $package"
done
for want in 'certificate: "platform"' 'privileged: true' 'system_ext_specific: true' 'platform_apis: true'; do
    has "$d/entry/Android.bp" "$want" 'entry Android.bp'
done
has "$d/entry/AndroidManifest.xml" 'com.android.settings.action.EXTRA_SETTINGS' 'entry manifest'
has "$d/entry/AndroidManifest.xml" 'com.android.settings.category.ia.homepage' 'entry manifest'
has "$d/entry/AndroidManifest.xml" 'android.permission.WRITE_SETTINGS' 'entry manifest'
has "$d/entry/src/org/lineageos/refresh/entry/AdaptiveRefreshEntryActivity.java" 'getSupportedModes' 'the entry reads the runtime modes'
has "$d/entry/src/org/lineageos/refresh/entry/AdaptiveRefreshEntryActivity.java" 'Display.getSupportedModes' 'the entry calls the named API'

# --- the picker must clear the window bar and answer the system dark mode ----
# (console 156ea02, ROM 2e88659: the stock action bar overlays the content and
# hid the Automatic row, and the unthemed activity stayed light on a dark
# system, night mode 2)
has "$d/entry/AndroidManifest.xml" 'android:theme="@style/PickerTheme"' 'the picker theme'
has "$d/entry/res/values/themes.xml" '<style name="PickerTheme" parent="@android:style/Theme.DeviceDefault.DayNight">' 'PickerTheme'
has "$d/entry/res/values/themes.xml" '<item name="android:windowActionBar">false</item>' 'PickerTheme hides the overlay bar'
has "$d/entry/res/values/themes.xml" '<item name="android:windowNoTitle">true</item>' 'PickerTheme hides the title'
# The console reads fr-FR and read English rows: the module ships translations,
# and every locale file covers exactly the default strings (no partial list).
shopt -s nullglob
locales=("$d"/entry/res/values-*/strings.xml)
shopt -u nullglob
[ "${#locales[@]}" -ge 1 ] || die "no locale strings: the picker stayed English on the fr-FR console"
default_names=$(sed -n 's/<string name="\([^"]*\)".*/\1/p' "$d/entry/res/values/strings.xml" | sort)
for file in "${locales[@]}"; do
    [ "$(sed -n 's/<string name="\([^"]*\)".*/\1/p' "$file" | sort)" = "$default_names" ] \
        || die "locale strings do not cover exactly the default set: $file"
done

echo "adaptive refresh tests passed"
