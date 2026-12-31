#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Host tests of the obtainium-store service: parsing, seeding, merging, and
# the merge rules that keep the user's edits and removals. The service runs
# with the device paths overridden through STORE_* variables and a stub
# curl. No device is used.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
overlay=$root/modules/apps/overlay
die() { printf "error: %s\n" "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }
has_log() { grep -Fq -- "$2" <<< "$1" || die "$3: the service did not log '$2' in: $1"; }

TMPDIR=${TMPDIR:-${HOME:-/tmp}}
tmp=$(mktemp -d "$TMPDIR/l46-store-test.XXXXXX")
if [ -z "${KEEP_STORE_TEST:-}" ]; then trap 'rm -rf "$tmp"' EXIT; fi
stub=$tmp/bin
mkdir -p "$stub"
cat > "$stub/curl" <<'STUB'
#!/usr/bin/env bash
# Serves $FETCH_BODY at any requested url, or refuses with $FETCH_RC.
if [ -n "${STUB_REFUSES:-}" ] && [ -f "$STUB_REFUSES" ]; then
    for arg in "$@"; do
        case $arg in *refuse*) rm -f -- "$STUB_REFUSES"; exit 1 ;; esac
    done
fi
[ -n "${FETCH_BODY:-}" ] || exit 1
out=
previous=
for arg in "$@"; do
    if [ "$previous" = -o ]; then out=$arg; fi
    case $arg in *refuse*) exit 1 ;; esac
    previous=$arg
done
[ -n "$out" ] || die "stub curl: no -o target"
printf "%s" "$FETCH_BODY" > "$out"
[ "${FETCH_RC:-0}" = 0 ] || exit "$FETCH_RC"
STUB
chmod +x "$stub/curl"

# The entry JSON files Obtainium keeps, one per app.
entry() { printf '{"id":"%s","url":"%s","name":"%s","categories":["%s"]}
' "$@"; }

# The C helpers compile for the host.
cc=${CC:-cc}
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -o "$tmp/parse" "$overlay/obtainium/parse.c"
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -I "$overlay/obtainium/prefs" -fsyntax-only \
    "$overlay/obtainium/prefs/obtainium-prefs.c" "$overlay/obtainium/prefs/prefs-merge.c"
android_stub=$root/modules/apps/tests/stub
"$cc" -std=c11 -O2 -Wall -Wextra -Werror -DOBTAINIUM_ANDROID=1 -I "$overlay/obtainium/prefs" -I "$android_stub" -fsyntax-only \
    "$overlay/obtainium/prefs/obtainium-prefs.c"
has "$overlay/obtainium/prefs/obtainium-prefs.c" '#if defined(OBTAINIUM_ANDROID)' "obtainium-prefs.c (device path)"
lacks "$overlay/obtainium/prefs/obtainium-prefs.c" dac_override "obtainium-prefs.c (no DAC bypass)"
# The helper merges once and exits 0: without oneshot init restarts it every five seconds, and
# the person's storage (packages.list, Obtainium's data) is there only once the user is unlocked.
prefs_rc=$overlay/obtainium/prefs/obtainium-prefs.rc
for want in '    disabled' '    oneshot' '    stdio_to_kmsg' \
    'on property:sys.boot_completed=1 && property:sys.user.0.ce_available=true' '    start obtainium-prefs'; do
    has "$prefs_rc" "$want" "obtainium-prefs.rc (one run after unlock)"
done

# The service script itself: no host path, no root.
for absent in "/home/" "/tmp/" "su " "setenforce"; do
    lacks "$overlay/obtainium/store.sh" "$absent" "store.sh (device-neutral)"
done
bash -n "$overlay/obtainium/store.sh"

fake=$tmp/fake
mkdir -p "$fake/data"
uid=$(id -u)
cat > "$fake/packages.list" <<EOF
dev.imranr.obtainium $uid 0 /data/user/0/dev.imranr.obtainium
EOF
pack=$tmp/pack.json
printf '{"apps":[%s,%s]}
' "$(entry c.e https://ex.test/c C Frontend)" "$(entry d.e https://ex.test/d D Utilities)" > "$pack"

run() { # prints the merged log of one cycle
    PATH="$stub:$PATH" OBTAINIUM_PARSE="$tmp/parse" \
        STORE_PACKAGES="$fake/packages.list" STORE_DATA_ROOT="$fake/data" \
        STORE_SOURCE_DIR="$fake/source" STORE_URLS="${STORE_URLS:-$fake/sources.list}" \
        STORE_WAIT=2 sh "$overlay/obtainium/store.sh" once 2>&1
}
list=$fake/data/dev.imranr.obtainium/files/app_data
state=$list/.store
source=$fake/source
mkdir -p "$source"

# 1. The declared apps are seeded once.
entry a.e https://ex.test/a A Emulator > "$source/a.e.json"
entry b.e https://ex.test/b B Streaming > "$source/b.e.json"
printf "%s
" "https://ex.test/no-such.pack.json" > "$fake/sources.list"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
out=$(run)
has_log "$out" "a.e.json added" "first cycle"
has_log "$out" "b.e.json added" "first cycle"
[ -f "$list/a.e.json" ] || die "a.e.json not seeded"
has "$list/a.e.json" '"id":"a.e"' "the seeded entry"
[ -f "$state/a.e.json.prev" ] || die "a.e.json.prev not tracked"
has_log "$out" "fetched https://ex.test/no-such.pack.json" "the url is fetched"

# 1b. A refused url fails the cycle, and the next cycle retries it: the
# service survives a failure and the entry lands when the url answers.
# The marker file the stub curl consumes once (its name is read there).
# shellcheck disable=SC2034  # the marker file the stub curl below consumes
STUB_REFUSES="$tmp/refused"
: > "$tmp/refused"
printf 'https://ex.test/refuse.json\nhttps://ex.test/no-such.pack.json\n' > "$fake/sources.list"
if PATH="$stub:$PATH" OBTAINIUM_PARSE="$tmp/parse" \
    STORE_PACKAGES="$fake/packages.list" STORE_DATA_ROOT="$fake/data" \
    STORE_SOURCE_DIR="$fake/source" STORE_URLS="$fake/sources.list" \
    STORE_WAIT=2 sh "$overlay/obtainium/store.sh" once > "$tmp/fail.log" 2>&1; then
    die "a cycle with a refused url exited 0"
fi
out=$(cat "$tmp/fail.log")
has_log "$out" "cannot fetch https://ex.test/refuse.json" "the failing url is logged"
entry e.e https://ex.test/e E Frontend > "$source/e.e.json"
printf 'https://ex.test/no-such.pack.json\n' > "$fake/sources.list"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
out=$(run)
has_log "$out" "e.e.json added" "the retry after the failure merged the entry"

# 2b. A refused source merges nothing: the whole list is refused.
entry f.e https://ex.test/f F Utilities > "$source/f.e.json"
printf '{"apps":[%s,{"id":"../escape","url":"https://ex.test/x"}]}\n' "$(entry g.e https://ex.test/g G Frontend)" > "$pack"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
if ! out=$(PATH="$stub:$PATH" OBTAINIUM_PARSE="$tmp/parse" \
    STORE_PACKAGES="$fake/packages.list" STORE_DATA_ROOT="$fake/data" \
    STORE_SOURCE_DIR="$fake/source" STORE_URLS="$fake/sources.list" \
    STORE_WAIT=2 sh "$overlay/obtainium/store.sh" once 2>&1); then
    : # the cycle ends non-zero with the refusal in its log
fi
has_log "$out" "unsafe id" "the unsafe entry refuses the list"
[ ! -e "$list/g.e.json" ] || die "a refused list still merged g.e: $(ls "$list/.store" "$list")"
entry h.e https://ex.test/h H Frontend > "$source/h.e.json"
printf '{"apps":[%s]}\n' "$(entry i.e https://ex.test/i I Utilities)" > "$pack"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
out=$(run)
has_log "$out" "i.e.json added" "the valid pack merged after the refusal"

# 3. A user edit of the source in the list is kept: the candidate the ROM
# declares does not override what the user now follows.
entry a.e https://ex.test/a A Emulator > "$source/a.e.json"
sed -i 's|ex.test/a|ex.test/user-choice|' "$list/a.e.json"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
out=$(run)
has "$list/a.e.json" 'ex.test/user-choice' "the user's source is kept"
[ -f "$state/a.e.json.prev" ] || die "the tracked copy must stay for the edit rule"

# 4. A user removal is never re-added.
rm -f "$list/a.e.json"
FETCH_BODY=$(cat "$pack"); export FETCH_BODY
out=$(run)
[ -f "$list/a.e.json" ] && die "a removed entry was re-added"
[ -f "$state/a.e.json.removed" ] || die "no removal marker"

exit 0
