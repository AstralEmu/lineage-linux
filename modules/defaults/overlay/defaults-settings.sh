#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# First-boot defaults through standard Android settings keys. Every step is
# recorded in a global setting only when it succeeded and never runs again, so
# a later choice of the user stays. A factory reset clears the records with
# the settings, so the defaults apply again. A failed step is retried at the
# next boot. The values come from /system_ext/etc/defaults/options.conf, which
# tools/integrate.py writes from the contract options and the caller's --option
# values. The settings, locksettings and cmd commands run as shell, the domain
# the service runs in: no SELinux rule is added.
# DEFAULTS_OPTIONS relocates the conf (tests); the default stays the fixed path.
set -u
CONF=${DEFAULTS_OPTIONS:-/system_ext/etc/defaults/options.conf}
status=0

value_of() { # <key>
    [ -r "$CONF" ] || return 1
    sed -n "s/^$1=//p" "$CONF" | head -n 1
}

run_step() { # <function>
    case $1 in
        screen_off_timeout) screen_off_timeout ;;
        peak_refresh_rate) peak_refresh_rate ;;
        min_refresh_rate) min_refresh_rate ;;
        lockscreen_disabled) lockscreen_disabled ;;
        night_mode) night_mode ;;
        wifi_scan_throttle) wifi_scan_throttle ;;
    esac
}

# option_value <conf key> <step>: sets value from the conf; rc 2 when the
# option carries no value in the conf (the generated form of an option the
# caller set no value for, e.g. the unset-by-default refresh rates): the step
# is skipped, nothing is written and nothing is recorded, so a caller that
# sets the value later still sees it applied at the next boot.
option_value() {
    value=$(value_of "$1")
    if [ -z "$value" ]; then
        echo "defaults-settings: step $2: no value in $CONF, skipped" >&2
        return 2
    fi
}

once() { # <step> <function>
    key=defaults_step_$1
    [ "$(settings get global "$key")" = 1 ] && return 0
    if run_step "$2"; then
        settings put global "$key" 1
    else
        case $? in
            2) ;; # the option is unset: skipped, not a failure, not recorded
            *)
                echo "defaults-settings: step $1 failed" >&2
                status=1
                ;;
        esac
    fi
}

is_number() {
    case $1 in
        ''|*[!0-9.]*) return 1 ;;
    esac
    [ "$(printf %s "$1" | tr -dc . | wc -c)" -le 1 ] || return 1
    case $1 in
        [.]*) return 1 ;;
        *[.]) return 1 ;;
    esac
    return 0
}

screen_off_timeout() {
    option_value screen_off_timeout screen_off_timeout || return
    is_number "$value" || return 1
    settings put system screen_off_timeout "$value"
}

peak_refresh_rate() {
    option_value peak_refresh_rate peak_refresh_rate || return
    is_number "$value" || return 1
    settings put system peak_refresh_rate "$value"
}

min_refresh_rate() {
    option_value min_refresh_rate min_refresh_rate || return
    is_number "$value" || return 1
    settings put system min_refresh_rate "$value"
}

lockscreen_disabled() {
    option_value lockscreen_disabled lockscreen_disabled || return
    case $value in
        true|false) ;;
        *) return 1 ;;
    esac
    locksettings set-disabled "$value"
}

night_mode() {
    option_value ui_night_mode night_mode || return
    case $value in
        yes|no|auto) ;;
        *) return 1 ;;
    esac
    cmd uimode night "$value"
}

wifi_scan_throttle() {
    option_value wifi_scan_throttle_enabled wifi_scan_throttle || return
    case $value in
        0) state=disabled ;;
        1) state=enabled ;;
        *) return 1 ;;
    esac
    # The throttle lives in the Wi-Fi config store, not in Settings.Global;
    # its shell command is root only (WifiShellCommand).
    cmd wifi set-scan-throttling-enabled "$state"
}

case ${1:-} in
user)
    once screen_off_timeout screen_off_timeout
    once peak_refresh_rate peak_refresh_rate
    once min_refresh_rate min_refresh_rate
    once lockscreen_disabled lockscreen_disabled
    once night_mode night_mode
    ;;
wifi)
    once wifi_scan_throttle wifi_scan_throttle
    ;;
*)
    echo "usage: defaults-settings <user|wifi>" >&2
    exit 2
    ;;
esac
exit "$status"
