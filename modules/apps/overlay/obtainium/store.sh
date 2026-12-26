#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# The Obtainium store of the apps module: fills and keeps the app list.
#
# One cycle:
#   1. every /product/etc/obtainium/apps/<id>.json (the caller declared the
#      additional apps in the uses input) is merged into Obtainium's list;
#   2. every source of /product/etc/obtainium/sources.list is fetched over
#      HTTPS (size cap, optional SHA-256, JSON shape validated by
#      obtainium-parse before anything is merged) and merged too.
# A cycle runs once the user storage is unlocked, then the fetch and the
# merge repeat every STORE_INTERVAL seconds (a day by default). A failure is
# logged and retried at the next cycle: the service never exits on one.
#
# The merge keeps the user's work: an entry whose source or name changed in
# the list is left alone, and a removed entry is never re-added. What
# Obtainium itself refreshes in an entry (version, dates, download urls) is
# not a user change: the service only tracks the source and the name it wrote.
#
# The paths carry the device defaults; the host test overrides them through
# the STORE_* variables.
set -u

tag=obtainium-store
package=dev.imranr.obtainium
packages_list=${STORE_PACKAGES:-/data/system/packages.list}
data_root=${STORE_DATA_ROOT:-/data/media/0/Android/data}
source_dir=${STORE_SOURCE_DIR:-/product/etc/obtainium/apps}
sources_file=${STORE_URLS:-/product/etc/obtainium/sources.list}
max_bytes=${STORE_MAX_BYTES:-16777216}
interval=${STORE_INTERVAL:-86400}
wait_max=${STORE_WAIT:-120}
parse_bin=${OBTAINIUM_PARSE:-obtainium-parse}

log_quiet() { echo "$tag: $*"; }
fail() { log_quiet "$*" >&2; }

uid_of() { # <package> prints the uid from packages.list, or fails
    while read -r name id _; do
        [ "$name" = "$1" ] && { echo "$id"; return 0; }
    done < "$packages_list"
    return 1
}

wait_for_dir() { # <path>
    waited=0
    while [ ! -d "$1" ]; do
        [ "$waited" -lt "$wait_max" ] || { fail "$1 is missing after ${wait_max}s"; return 1; }
        sleep 1
        waited=$((waited + 1))
    done
}

uid=
list_dir=
state_dir=
stage_dir=

# The list lives in Obtainium's external data, which media_rw owns: the
# created entries go to Obtainium's UID, mode first, since after the chown
# this process no longer owns the entry.
hand_over() { # <mode> <path>
    chmod "$1" "$2" && chown "$uid" "$2"
}

install_entry() { # <candidate> <target> <prev>
    if cp -- "$1" "$2.part" && hand_over 660 "$2.part" && mv -f -- "$2.part" "$2" && cp -- "$1" "$3"; then
        return 0
    fi
    rm -f -- "$2.part"
    return 1
}

# One entry of the desired list.
merge_one() { # <candidate file>
    id=${1##*/}
    target=$list_dir/$id
    prev=$state_dir/$id.prev
    removed=$state_dir/$id.removed
    [ -e "$removed" ] && return 0
    if [ -f "$target" ]; then
        if [ ! -f "$prev" ]; then
            log_quiet "$id exists and is not ours: leaving alone"
            return 0
        fi
        # A user edit moves the source or the name; Obtainium's own refreshes
        # of versions and download urls do not.
        our_url=$($parse_bin --get "$prev" url 2>/dev/null)
        our_name=$($parse_bin --get "$prev" name 2>/dev/null)
        now_url=$($parse_bin --get "$target" url 2>/dev/null)
        now_name=$($parse_bin --get "$target" name 2>/dev/null)
        if [ "$our_url" != "$now_url" ] || [ "$our_name" != "$now_name" ]; then
            log_quiet "$id was edited in the list: leaving alone"
            return 0
        fi
        if cmp -s -- "$1" "$prev"; then
            return 0
        fi
        if install_entry "$1" "$target" "$prev"; then
            log_quiet "$id updated"
        else
            fail "cannot update $id"
            return 1
        fi
        return 0
    fi
    if [ -f "$prev" ]; then
        mv -f -- "$prev" "$removed"
        log_quiet "$id was removed from the list: not re-added"
        return 0
    fi
    if install_entry "$1" "$target" "$prev"; then
        log_quiet "$id added"
    else
        fail "cannot add $id"
        return 1
    fi
}

fetch_tool() { # prints the fetch command to use, or fails
    if command -v curl >/dev/null 2>&1; then echo curl; return 0; fi
    if command -v wget >/dev/null 2>&1; then echo wget; return 0; fi
    return 1
}

fetch_to() { # <url> <tmp>; 0 when the body was fetched within the cap
    case $1 in
        https://*) ;;
        *) fail "not an HTTPS source: $1"; return 1 ;;
    esac
    case $fetcher in
        curl)
            curl -fsSL --proto =https --proto-redir =https --tlsv1.2 --max-time 300 --max-filesize "$max_bytes" -o "$2" -- "$1" && return 0 ;;
        wget)
            wget -q -O - --timeout=60 -- "$1" | head -c $((max_bytes + 1)) > "$2" && return 0 ;;
    esac
    return 1
}

sha256_of() { sha256sum -- "$1" 2>/dev/null | awk '{print $1}'; }

# The source lines are a URL, or "SHA256 <hex> URL" when the caller pinned the
# content of the list. A line that is neither is a configuration error, logged
# and skipped.
cycle() {
    uid=$(uid_of "$package") || { fail "$package is not installed, waiting"; return 1; }
    wait_for_dir "$data_root" || return 1

    # The group Android/data carries on this device.
    gid=$(stat -c %g "$data_root")
    hand_over_uid() { chmod "$1" "$2" && chown "$uid:$gid" "$2"; }
    dir=$data_root
    for part in "$package" files app_data; do
        dir=$dir/$part
        if [ ! -d "$dir" ]; then
            mkdir "$dir" && hand_over_uid 2770 "$dir" || return 1
        fi
    done
    list_dir=$dir
    state_dir=$list_dir/.store
    stage_dir=$state_dir/stage
    if [ ! -d "$state_dir" ]; then
        mkdir "$state_dir" && hand_over_uid 2770 "$state_dir" || return 1
    fi
    mkdir -p -- "$stage_dir" || return 1

    status=0
    # The ROM's own additional apps, every cycle (a rebuild can change them).
    for source in "$source_dir"/*.json; do
        [ -f "$source" ] || break
        cp -- "$source" "$stage_dir/${source##*/}" || status=1
    done
    # The export lists the ROM follows, fetched over HTTPS.
    fetcher=$(fetch_tool) || {
        log_quiet "no curl or wget on this device: the lists follow at the next cycle"
    }
    if [ -n "${fetcher:-}" ] && [ -f "$sources_file" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            case $line in
                ''|'#'*) continue ;;
            esac
            expected=
            # The line format is whitespace separated by design.
            # shellcheck disable=SC2086
            set -- $line
            case $# in
                1) url=$1 ;;
                3)
                    case $1 in
                        SHA256|sha256) expected=$2; url=$3 ;;
                        *) fail "bad sources line: $line"; status=1; continue ;;
                    esac
                    ;;
                *) fail "bad sources line: $line"; status=1; continue ;;
            esac
            body=$stage_dir/.body
            sub=$stage_dir/.incoming
            rm -rf -- "$sub"
            fetch_to "$url" "$body" || { fail "cannot fetch $url"; status=1; continue; }
            if [ -n "$expected" ]; then
                found=$(sha256_of "$body")
                [ "$found" = "$expected" ] || { fail "$url: SHA-256 is ${found:-none}, expected $expected"; continue; }
            fi
            mkdir -p -- "$sub"
            if ! $parse_bin "$body" "$sub"; then
                fail "$url: refusing to merge: the JSON does not hold a valid list"
                rm -rf -- "$sub"
                continue
            fi
            for staged in "$sub"/*.json; do
                [ -f "$staged" ] || break
                mv -f -- "$staged" "$stage_dir/${staged##*/}"
            done
            log_quiet "fetched $url"
        done < "$sources_file"
    fi
    for staged in "$stage_dir"/*.json; do
        [ -f "$staged" ] || break
        merge_one "$staged" || status=1
    done
    rm -rf -- "$stage_dir"
    return "$status"
}

if [ "${1:-}" = once ]; then
    cycle
    exit $?
fi
while :; do
    if ! cycle; then
        printf 'obtainium-store: cycle failed, retrying in %s\n' "$interval" >&2
    fi
    sleep "$interval"
done

