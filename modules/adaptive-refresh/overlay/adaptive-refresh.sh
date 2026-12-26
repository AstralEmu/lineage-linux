#!/system/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Adaptive refresh rate of the panels. The bounds the platform's mode director
# works from (peak_refresh_rate/min_refresh_rate) follow the need of the app in
# focus, detected from what the app itself declares at runtime: the frame rate
# vote of its window in dumpsys SurfaceFlinger. The fixed rate a user picks in
# the Settings entry (adaptive_refresh_mode) overrides that vote. No rate is
# written anywhere in this script: the decision reads the runtime mode list of
# the panels at every tick (the same list an app gets with
# Display.getSupportedModes(), read here from the display service dump through
# supported modes). All state lives in the settings; nothing is written unless
# the target changes. ADAPTIVE_CONF relocates the conf in the tests; the
# default path is the one the product fragment installs.
CONF=${ADAPTIVE_CONF:-/system_ext/etc/adaptive-refresh/options.conf}
KEY=adaptive_refresh_mode
PEAK_KEY=peak_refresh_rate
MIN_KEY=min_refresh_rate
RECORD=adaptive_refresh_seed
INTERVAL=${ADAPTIVE_INTERVAL:-5}

last_peak=
last_min=
last_asleep=

log() { echo "adaptive-refresh: $*" >&2; }

is_number() {
    case $1 in
        ''|*[!0-9.]*) return 1 ;;
    esac
    [ "$(printf %s "$1" | tr -dc . | wc -c)" -le 1 ] || return 1
    case $1 in
        [.]*|*[.]) return 1 ;;
    esac
    return 0
}

same_rate() { # <a> <b>: two rates within the rounding of one mode
    awk -v a="$1" -v b="$2" 'BEGIN { d = a - b; if (d < 0) d = -d; exit !(d < 0.5) }'
}

conf_value() { # <key>
    [ -r "$CONF" ] || return 1
    sed -n "s/^$1=//p" "$CONF" | head -n 1
}

setting_get() { settings get system "$1"; }
setting_put() { settings put system "$1" "$2"; }
record_get() { settings get global "$1"; }
record_put() { settings put global "$1" "$2"; }

launcher_pkg() {
    # the package of the home screens, read from the platform, never named here
    cmd shortcut get-default-launcher 2>/dev/null |
        sed -n 's/^Launcher: ComponentInfo{\([^/]*\)\/.*/\1/p' | head -n 1
}

# rates: the refresh rates every panel carries, printed ascending. The runtime
# mode list of each panel is read from the display service dump and the rates
# all the panels share are the usable ones:
# this is the Display.getSupportedModes equivalent of a shell service.
rates() {
    dumpsys display 2>/dev/null | grep 'supportedModes \[' | awk '
        /DisplayDeviceInfo/ {
            n++; line = $0
            while (match(line, /fps=[0-9.]+/)) {
                r = int(substr(line, RSTART + 4, RLENGTH - 4) + 0.5)
                key = r SUBSEP n
                if (!(key in marked)) { marked[key] = 1; hit[r]++ }
                line = substr(line, RSTART + RLENGTH)
            }
        }
        END {
            if (!n) exit 1
            m = 0
            for (r in hit) if (hit[r] == n) list[m++] = r + 0
            if (m == 0) exit 1
            for (i = 0; i < m - 1; i++)
                for (j = i + 1; j < m; j++)
                    if (list[j] < list[i]) { t = list[i]; list[i] = list[j]; list[j] = t }
            out = list[0]
            for (i = 1; i < m; i++) out = out " " list[i]
            print out
        }'
}

# votes: one line per window that named its need to the platform:
# <package> <requested Hz> <frame rate category>, the strongest vote per package.
votes() {
    dumpsys SurfaceFlinger 2>/dev/null | awk '
        /requestedFrameRate/ {
            if (!match($0, /VRI-[A-Za-z0-9._]+/)) next
            pkg = substr($0, RSTART + 4, RLENGTH - 4)
            hz = -1
            if (match($0, /requestedFrameRate: \{[0-9.]+ Hz/)) {
                s = substr($0, RSTART + 21, RLENGTH - 21)
                sub(/ Hz.*/, "", s)
                hz = s + 0
            }
            if (hz < 0) next
            cat = ""
            if (match($0, /FrameRateCategory::[A-Za-z]+/))
                cat = substr($0, RSTART + 19, RLENGTH - 19)
            if (!(pkg in best) || hz > best[pkg]) { best[pkg] = hz; cat_b[pkg] = cat }
        }
        END { for (pkg in best) print pkg, best[pkg], cat_b[pkg] }
    '
}

vote_of() { # <pkg>: its strongest window need as "Hz category", empty when none
    votes | awk -v p="$1" '$1 == p { print $2, $3; exit }'
}

focus_pkgs() {
    dumpsys window 2>/dev/null |
        sed -n 's/^ *mCurrentFocus=Window{[^}]* u0 \([A-Za-z0-9._]\{1,\}\)\/.*/\1/p' |
        awk '!seen[$1]++'
}

awake() { dumpsys power 2>/dev/null | grep -q "mWakefulness=Awake"; }

seed() {
    case $(record_get "$RECORD") in
        1) return 0 ;;
    esac
    case $(setting_get "$KEY") in
        null|'') ;;
        *)
            # a choice already in the mode key is never overwritten, and stays
            # retired by its record across boots (a factory reset clears both)
            record_put "$RECORD" 1
            log "the mode key already carries a choice"
            return 0
            ;;
    esac
    mode=$(conf_value mode)
    if [ -z "$mode" ]; then
        log "no mode in $CONF, seed skipped"
        return 0
    fi
    case $mode in
        auto) ;;
        *)
            is_number "$mode" || { log "the mode value is refused, seed failed"; return 1; }
            ;;
    esac
    if setting_put "$KEY" "$mode"; then
        record_put "$RECORD" 1
        log "the mode option is seeded"
    fi
}

apply() { # <peak Hz> <min Hz> <kind>
    peak=$1
    min=$2
    kind=$3
    if [ "$last_peak" = "$peak" ] && [ "$last_min" = "$min" ]; then
        return 0
    fi
    peak_now=$(setting_get "$PEAK_KEY")
    case $peak_now in null|'') peak_set= ;; *) peak_set=1 ;; esac
    min_now=$(setting_get "$MIN_KEY")
    case $min_now in null|'') min_set= ;; *) min_set=1 ;; esac
    if [ -n "$peak_set" ] && [ -n "$min_set" ] \
        && same_rate "$peak_now" "$peak" && same_rate "$min_now" "$min"; then
        last_peak=$peak
        last_min=$min
        return 0
    fi
    if setting_put "$PEAK_KEY" "$peak" && setting_put "$MIN_KEY" "$min"; then
        log "bounds $peak Hz peak, $min Hz min ($kind)"
        last_peak=$peak
        last_min=$min
    else
        log "the bounds could not be written"
    fi
}

tick() {
    seed
    list=$(rates) || { log "no common supported modes in the panels, skipped"; return 0; }
    low=${list%% *}
    high=$list
    for word in $list; do high=$word; done

    target=
    kind=
    value=$(setting_get "$KEY")
    case $value in null|'') value= ;; esac

    if is_number "$value"; then
        listed=
        for rate in $list; do
            if same_rate "$value" "$rate"; then listed=1; break; fi
        done
        if [ -n "$listed" ]; then
            target="$value $value"
            kind=fixed
        else
            log "the panel does not support the fixed mode value, wide bounds kept"
        fi
    elif [ -n "$value" ]; then
        # a value that names neither auto nor a rate is refused, never written
        log "the mode value is refused, wide bounds kept"
    fi

    if [ -z "$target" ]; then
        if ! awake; then
            [ "$last_asleep" = 1 ] || log "the device is asleep"
            last_asleep=1
            return 0
        fi
        last_asleep=

        top=
        home=$(launcher_pkg)
        for pkg in $(focus_pkgs); do
            case $pkg in
                com.android.systemui|"$home") ;;
                *) top="$top $pkg" ;;
            esac
        done
        top=${top# }
        case $(printf %s "$top" | wc -w) in
            0)
                target="$low $low"
                kind=idle
                ;;
            1)
                vote=$(vote_of "$top")
                hz='' cat=''
                case $vote in
                    ''|' ') ;;
                    *)
                    hz=${vote%% *}
                    cat=${vote#* }
                    [ "$hz" = "$cat" ] && cat=
                    ;;
                esac
                case $cat in
                    High*)
                        target="$high $high"
                        kind=game
                        ;;
                    *)
                    if [ -n "$hz" ] && same_rate "$hz" "$high"; then
                        target="$high $high"
                        kind=game
                    elif [ -n "$hz" ] && same_rate "$hz" "$low"; then
                        target="$low $low"
                        kind=video
                    else
                        target="$high $low"
                        kind=default
                    fi
                    ;;
                esac
                ;;
            *)
                # several apps hold a focus at once: no single need, the widest
                target="$high $low"
                kind=default
                ;;
        esac
    fi

    apply "${target%% *}" "${target#* }" "$kind"
}

loop() {
    while :; do
        tick
        sleep "$INTERVAL"
    done
}

case ${1:-} in
    tick) tick ;;
    seed) seed ;;
    loop) loop ;;
    *)
        echo "usage: adaptive-refresh <tick|seed|loop>" >&2
        exit 2
        ;;
esac
