#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# The runtime behaviour of the defaults module, with command shims: the
# settings steps apply their conf value once, keep a later user choice, and
# the swappiness helper writes the value it is given or skips cleanly.
# Run from the repository root: bash modules/defaults/tests/test.sh
set -u
cd "$(dirname "$0")/../../.." || exit 2
root=$PWD
work=$(mktemp -d "${TMPDIR:-/tmp}/defaults.XXXXXX") || exit 2
trap 'rm -rf "$work"' EXIT
shims=$work/bin
mkdir -p "$shims"
PATH="$shims:$PATH"
export PATH

state=$work/settings.tsv
: > "$state"
export STATE_FILE="$state"

fail() {
    echo "FAIL: $1" >&2
    exit 1
}

# got <namespace> <key> <expected>: the state the shims recorded
got() {
    value=$(awk -F '\t' -v n="$1" -v k="$2" '$1 == n && $2 == k { print $3; exit }' "$state")
    value=${value:-null} # absent reads as settings does: null
    [ "$value" = "$3" ] || fail "$1.$2: $value, expected $3"
}

has() { # <file> <fixed string> <label>
    grep -qF -- "$2" "$1" || fail "$3: missing $2"
}

run_settings() {
    failed=0
    for group in user wifi; do
        sh "$root/modules/defaults/overlay/defaults-settings.sh" "$group" 2>>"$work/err" >/dev/null || failed=1
    done
    return "$failed"
}

# settings get|put <namespace> <key> [value], one TSV state file
cat > "$shims/settings" <<'SHEOF'
#!/bin/sh
set -eu
action=$1
ns=$2
key=$3
if [ "$action" = get ]; then
    awk -F '\t' -v n="$ns" -v k="$key" '$1 == n && $2 == k { print $3; found = 1 } END { if (!found) print "null" }' "$STATE_FILE"
elif [ "$action" = put ]; then
    value=$4
    tmp=$STATE_FILE.new
    awk -F '\t' -v n="$ns" -v k="$key" '$1 == n && $2 == k { next } { print }' "$STATE_FILE" > "$tmp"
    printf '%s\t%s\t%s\n' "$ns" "$key" "$value" >> "$tmp"
    mv "$tmp" "$STATE_FILE"
fi
SHEOF
chmod +x "$shims/settings"

# locksettings set-disabled <true|false>
cat > "$shims/locksettings" <<'LEOF'
#!/bin/sh
set -eu
[ "$1" = set-disabled ] || exit 2
case $2 in
    true|false) ;;
    *) exit 1 ;;
esac
printf '%s\t%s\t%s\n' secure lockscreen_disabled "$2" >> "$STATE_FILE"
LEOF
chmod +x "$shims/locksettings"

# cmd uimode night <yes|no|auto>
cat > "$shims/cmd" <<'CEOF'
#!/bin/sh
set -eu
if [ "$1 $2" = "wifi set-scan-throttling-enabled" ]; then
    printf '%s\t%s\t%s\n' wifi scan_throttle "$3" >> "$STATE_FILE"
    exit 0
fi
[ "$1" = uimode ] && [ "$2" = night ] || exit 2
case $3 in
    yes|no|auto) ;;
    *)
        echo "cmd: bad night mode $3" >&2
        exit 1
        ;;
esac
printf '%s\t%s\t%s\n' secure ui_night_mode "$3" >> "$STATE_FILE"
CEOF
chmod +x "$shims/cmd"
cat > "$shims/getprop" <<'GPS2EOF'
#!/bin/sh
echo "$1" >> "$GETPROP_LOG"
case $1 in
    vendor.post_boot.parsed) f=${DEFAULTS_PARSED_FILE:-} ;;
    *) f=${DEFAULTS_SVC_FILE:-} ;;
esac
val=$(cat "$f" 2>/dev/null)
if [ -n "$val" ]; then printf '%s\n' "$val"; fi
GPS2EOF
chmod +x "$shims/getprop"
cat > "$shims/sleep" <<'SLEEP2EOF'
#!/bin/sh
echo tick >> "$SLEEP_LOG"
SLEEP2EOF
chmod +x "$shims/sleep"
cat > "$shims/log" <<'LOG2EOF'
#!/bin/sh
echo "log: $*" >&2
LOG2EOF
chmod +x "$shims/log"
: > "$work/sleeps"
export SLEEP_LOG="$work/sleeps"
: > "$work/parsed-unset"
: > "$work/parsed-set"
printf 1 > "$work/parsed-set"
export DEFAULTS_PARSED_FILE="$work/parsed-unset"
# every getprop read is logged, so a test can pin which signal was polled
GETPROP_LOG=$work/getprops.log
: > "$GETPROP_LOG"
export GETPROP_LOG
printf stopped > "$work/init_svc"
export DEFAULTS_SVC_FILE="$work/init_svc"

conf=$work/options.conf
export DEFAULTS_OPTIONS="$conf"

# 1. every step applies its conf value once
cat > "$conf" <<'CFOEOF'
screen_off_timeout=300000
peak_refresh_rate=120
min_refresh_rate=120
lockscreen_disabled=true
ui_night_mode=yes
wifi_scan_throttle_enabled=0
vm_swappiness=0
CFOEOF
run_settings || fail "first run failed"
got system screen_off_timeout 300000
got system peak_refresh_rate 120
got system min_refresh_rate 120
got secure lockscreen_disabled true
got secure ui_night_mode yes
got wifi scan_throttle disabled
got global defaults_step_screen_off_timeout 1
got global defaults_step_night_mode 1
got global defaults_step_wifi_scan_throttle 1

# 2. a second run keeps the applied values although the conf changed
printf 'peak_refresh_rate=90\n' >> "$conf"
run_settings || fail "second run failed"
got system peak_refresh_rate 120

# 3. a user choice pre-recorded is kept
{
    printf 'global\tdefaults_step_screen_off_timeout\t1\nsystem\tscreen_off_timeout\t456000\n'
    printf 'global\tdefaults_step_peak_refresh_rate\t1\nsystem\tpeak_refresh_rate\t120\n'
    printf 'global\tdefaults_step_min_refresh_rate\t1\nsystem\tmin_refresh_rate\t120\n'
    printf 'global\tdefaults_step_lockscreen_disabled\t1\nsecure\tlockscreen_disabled\ttrue\n'
    printf 'global\tdefaults_step_night_mode\t1\nsecure\tui_night_mode\tyes\n'
    printf 'global\tdefaults_step_wifi_scan_throttle\t1\nglobal\twifi_scan_throttle_enabled\t0\n'
} > "$state"
run_settings || fail "user-choice run failed"
got system screen_off_timeout 456000

# 4. an invalid value fails its step without recording or writing it
: > "$state"
cat > "$conf" <<'CFOEOF'
screen_off_timeout=300000
peak_refresh_rate=120
min_refresh_rate=120
lockscreen_disabled=true
ui_night_mode=banana
wifi_scan_throttle_enabled=0
CFOEOF
! run_settings || fail "invalid value must fail the run"
has "$work/err" 'step night_mode failed' 'invalid value stderr'
got global defaults_step_night_mode null
got secure ui_night_mode null
got system screen_off_timeout 300000

# 5. an unset option (an empty value line) is skipped, not a failure, not recorded
: > "$state"
cat > "$conf" <<'CFOEOF'
screen_off_timeout=300000
peak_refresh_rate=
lockscreen_disabled=true
ui_night_mode=yes
wifi_scan_throttle_enabled=0
CFOEOF
run_settings || fail "unset run failed"
has "$work/err" 'no value in' 'unset stderr'
got system peak_refresh_rate null
got system min_refresh_rate null
got global defaults_step_peak_refresh_rate null
got global defaults_step_min_refresh_rate null
got system screen_off_timeout 300000
got global defaults_step_screen_off_timeout 1

# 6. a value set later still applies: an unset step recorded nothing
printf 'min_refresh_rate=60\n' >> "$conf"
run_settings || fail "unset-then-set run failed"
got system peak_refresh_rate null
got system min_refresh_rate 60
got global defaults_step_min_refresh_rate 1

# the swappiness helper
proc=$work/proc-file
: > "$proc"
export DEFAULTS_PROC="$proc"
run_swap() {
    sh "$root/modules/defaults/overlay/init/defaults-swappiness.sh" 2>"$work/err2" >/dev/null
}

# 7. the configured value is written, resolved by the vendor completion prop:
# no kernel-post-boot state read behind it (the svc read is denied to the
# helper's domain on the Thor, tk-ef0a60)
printf 'vm_swappiness=7\n' >> "$conf"
: > "$GETPROP_LOG"
DEFAULTS_PARSED_FILE="$work/parsed-set" run_swap || fail "swappiness run failed"
[ "$(cat "$proc")" = 7 ] || fail "swappiness value"
[ "$(head -n 1 "$GETPROP_LOG")" = vendor.post_boot.parsed ] \
    || fail "swappiness wait: the vendor completion prop is not polled first ($(head -n 1 "$GETPROP_LOG"))"
if grep -q 'init.svc.kernel-post-boot' "$GETPROP_LOG"; then
    fail "swappiness wait: the svc state was polled although the prop resolved"
fi

# 8. without the key: the old value kept and a log line
cp "$conf" "$conf.bak"
grep -v '^vm_swappiness=' "$conf.bak" > "$conf"
run_swap || fail "swappiness without key failed"
has "$work/err2" 'no vm_swappiness value' 'swappiness without key stderr'
[ "$(cat "$proc")" = 7 ] || fail "swappiness value kept"

# 9. a node that cannot be written (absent, so root fails on it too): skipped
printf 'vm_swappiness=12\n' >> "$conf"
DEFAULTS_PROC="$work/absent/swappiness" run_swap || fail "swappiness unwritable run failed"
has "$work/err2" 'not writable' 'swappiness unwritable stderr'
[ "$(cat "$proc")" = 7 ] || fail "the unwritable run touched the node"

# 10. the boot race (backport of the tk-ef0a60 gating): the helper polls the
# vendor completion prop first (set after the vendor's swappiness and governor
# writes, readable where the init.svc status is denied to the domain) and the
# rc triggers only what init dispatches: boot_completed and charger, never an
# init.svc property.
printf stopped > "$DEFAULTS_SVC_FILE"
rc_path=$root/modules/defaults/overlay/init/defaults-swappiness.rc
has "$rc_path" 'on property:sys.boot_completed=1' 'rc (boot_completed trigger)'
! grep -qE "on property:init.svc" "$rc_path" || fail "rc: an init.svc trigger never acts (tk-ef0a60)"
has "$rc_path" 'on charger' 'rc (charger trigger)'
helper=$root/modules/defaults/overlay/init/defaults-swappiness.sh
p=$(grep -n -F 'vendor.post_boot.parsed' "$helper" | head -n 1 | cut -d: -f1 || :)
s=$(grep -n -F 'init.svc.kernel-post-boot' "$helper" | head -n 1 | cut -d: -f1 || :)
[ -n "$p" ] && [ -n "$s" ] && [ "$p" -lt "$s" ] \
    || fail "helper: the vendor completion prop is not polled before the svc state (parsed=$p svc=$s)"
has "$helper" 'getprop vendor.post_boot.parsed' 'helper (waits on the vendor completion prop)'
has "$helper" 'getprop init.svc.kernel-post-boot' 'helper (the svc state stays the fallback)'
has "$helper" '-ge 120' 'helper (bounded wait)'
# 11. a tree without the parsed prop: the kernel-post-boot state is the
# fallback signal, still after the prop was polled first
: > "$GETPROP_LOG"
DEFAULTS_PARSED_FILE="$work/parsed-unset" run_swap || fail "swappiness post-boot run failed"
[ "$(cat "$proc")" = 12 ] || fail "swappiness post-boot value"
[ "$(head -n 1 "$GETPROP_LOG")" = vendor.post_boot.parsed ] \
    || fail "fallback: the vendor completion prop is not polled first"
# 12. neither signal: bounded wait, no write, exit 1
printf running > "$DEFAULTS_SVC_FILE"
: > "$SLEEP_LOG"
DEFAULTS_PARSED_FILE="$work/parsed-unset" run_swap && fail "swappiness timeout run must fail"
has "$work/err2" 'never stopped' 'swappiness timeout stderr'
[ "$(cat "$proc")" = 12 ] || fail "swappiness timeout kept the value"
[ "$(wc -l < "$SLEEP_LOG")" -ge 120 ] || fail "the wait is bounded at 120 s"
echo "defaults tests passed"
