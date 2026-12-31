#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L68: the double tap of a finger on PcTerminal's terminal view is the pair the screen itself
# resolves, not the pair one character cell resolves. The owner's session on 156ea02 (ROM 6c774a8,
# keyboard hidden before each try, prompt at 'ls /etc/hostn'): two input taps at (600,600) and
# (600,600) completed to 'ls /etc/hostname '; (600,600) then (640,610) completed nothing. Cause:
# ui/Mouse.kt ClickCounter counts a repeat only when the two presses sit on the same character cell
# within the double click time measured press to press, and TouchGestures (0018) reused it for the
# finger. Second effect seen: the first tap showed the pinned keyboard at once, and a second tap
# landed on its keys ('ty' got typed).
#
# Now: the finger's double tap is counted the double tap detector's way - the next press arrives
# within the double tap time from the previous lift (up to down) and within the double tap slop
# (ViewConfiguration) from the previous press - while the mouse's double click keeps its one
# character cell counter, word and line selection unchanged. And a finger's keyboard ask waits: its
# press takes the pending ask back and its lift asks once the window has passed, so the taps of one
# double tap never land on the keys the first tap opened. Nothing here starts a container or a
# device: the anchors carry the mechanism, the red runs and the stale check below carry the bite.
# When this host holds a synced tree, the patched sources also compile with the tree's own kotlinc and the Soong
# classpath the tree recorded: the ROM pass is what caught doubleTapMs declared in one composable and used by another.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l68-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

python3 -I - "$root/contract/interfaces.json" <<'PY' > "$work/pin.env"
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
read -r terminal_url terminal_pin < "$work/pin.env"
grep -Eq '^[0-9a-f]{40}$' <<< "$terminal_pin" || die "the contract pin is not a commit"
cache=${L68_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l68}
checkout=${cache}/PcTerminal
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "$checkout"
    git -C "$checkout" init -q
    git -C "$checkout" fetch -q --depth 1 "$terminal_url" "$terminal_pin"
    git -C "$checkout" checkout -q FETCH_HEAD
fi
[ "$(git -C "$checkout" rev-parse HEAD)" = "$terminal_pin" ] || die "$checkout is not at the pin $terminal_pin"
[ -z "$(git -C "$checkout" status --porcelain)" ] || die "$checkout: the pin checkout is modified"

prepare() { # <destination>: the pin with the module patch set applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$checkout" "$dest"
    for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
        git -C "$dest" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

checks() { # <target>: the double tap and keyboard ask anchors of the patched sources
    local app="$1/src/org/lineageos/pcterminal" failed=0
    [ -f "$app/ui/Mouse.kt" ] && [ -f "$app/ui/TerminalView.kt" ] && [ -f "$app/ui/SoftKeyboard.kt" ] \
        || die "the PcTerminal ui sources are missing"
    has() { # <file> <anchor...>: every anchor is on the file
        local file=$1 anchor
        shift
        for anchor in "$@"; do
            grep -Fq -- "$anchor" "$file" || return 1
        done
    }
    if ! has "$app/ui/Mouse.kt" 'TapCounter(doubleClickMs, doubleTapSlopPx)' 'tapCount = taps.count(pressedAtMs, change.position)'; then
        printf 'FAIL D1 no tap counter of the screen pairs feeds the finger gestures (the route is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" '(last - at).getDistance() <= slopPx'; then
        printf 'FAIL D2 a finger double tap is not read by the double tap slop (the distance is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'pressedAtMs - liftedAtMs <= timeoutMs'; then
        printf 'FAIL D3 a finger double tap is not timed from the previous lift (the up-to-down window is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'taps.lifted(change.uptimeMillis, started)'; then
        printf 'FAIL D4 the lift of a tap opens no pairing window\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'android.view.ViewConfiguration.get(context).scaledDoubleTapSlop'; then
        printf 'FAIL D5 the view hands the double tap slop of the screen to no handler (the wiring is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'keyboard.hold()'; then
        printf 'FAIL D6 a press of a finger takes no pending keyboard ask back\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'keyboard.showLater(doubleTapMs)'; then
        printf 'FAIL D7 the lift of a finger asks for the keyboard before its double tap window has passed\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'keyboard.show()'; then
        printf 'FAIL D8 a pen lost the keyboard ask it had (the immediate ask is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'clicks.count(change.uptimeMillis, findCell(change.position))' 'private val clicks = ClickCounter(doubleClickMs)'; then
        printf 'FAIL D9 the mouse double click lost its cell counter (word and line selection changed)\n'
        failed=1
    fi
    if ! has "$app/ui/SoftKeyboard.kt" 'pending?.cancel()'; then
        printf 'FAIL D10 a newer keyboard ask does not take an older pending one back\n'
        failed=1
    fi
    if ! has "$app/ui/SoftKeyboard.kt" 'delay(delayMs)'; then
        printf 'FAIL D11 a delayed ask does not wait its double tap window before it asks\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'doubleTapMs: Long,'; then
        printf 'FAIL D12 TerminalCanvas takes the double tap window through no parameter\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'doubleTapMs, onSize,'; then
        printf 'FAIL D13 the call of TerminalCanvas hands over no double tap window\n'
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf '%s\n' 'ok D1 the finger gestures count their taps by the screen pairs (the route)'
    printf '%s\n' 'ok D2 a finger double tap is read by the double tap slop'
    printf '%s\n' 'ok D3 a finger double tap is timed from the previous lift (up to down)'
    printf '%s\n' 'ok D4 the lift of a tap opens the pairing window'
    printf '%s\n' 'ok D5 the view hands the double tap slop of the screen to the handler'
    printf '%s\n' 'ok D6 a press of a finger takes the pending keyboard ask back'
    printf '%s\n' 'ok D7 the lift of a finger asks after its double tap window has passed'
    printf '%s\n' 'ok D8 a pen keeps the keyboard ask it had'
    printf '%s\n' 'ok D9 the mouse double click keeps its cell counter (selection unchanged)'
    printf '%s\n' 'ok D10 a newer keyboard ask takes an older pending one back'
    printf '%s\n' 'ok D11 a delayed ask waits its window before it asks'
    printf '%s\n' 'ok D12 TerminalCanvas takes the double tap window as a parameter'
    printf '%s\n' 'ok D13 the call of TerminalCanvas hands the double tap window over'
    printf '%s\n' '13 checks, 0 failed'
}

# ---- the patched pin ------------------------------------------------------------------------
prepare "$work/patched"
out=$(checks "$work/patched") || { printf '%s\n' "$out" >&2; die 'a check fails on the patched pin'; }
grep -Eq '^13 checks, 0 failed$' <<< "$out" || die "unexpected summary: $out"
printf '%s\n' "$out"
printf 'pin: PcTerminal %s\n' "$terminal_pin"

# ---- the patched sources compile (when a synced tree is on this host) --------
# Soong compiles the PcTerminal Kotlin at ROM build time; the ROM pass caught
# doubleTapMs declared in the PcTerminal composable and used by TerminalCanvas,
# another composable. The check replays the module's own kotlinc step on the
# patched pin: the tree gen-kotlin-build-file build file, the Soong classpath
# the tree recorded, every Kotlin file of the module, not only the ones the
# patches touch (the module holds no Java file). Without a tree the check says
# what it lacks; the first ROM build stays the authority there.
tree=${L68_TREE:-$HOME/.cache/astraloid/tree}
kotlinc=$tree/external/kotlinc/bin/kotlinc
classpath=$tree/out/soong/.intermediates/packages/apps/PcTerminal/PcTerminal/android_common/kotlinc/classpath.rsp
compose=$tree/out/soong/.intermediates/external/kotlin-compose-compiler/kotlin-compose-compiler-hosted/linux_glibc_common/local-combined/kotlin-compose-compiler-hosted.jar
genkotlin=$tree/out/host/linux-x86/bin/gen-kotlin-build-file
jdk=$tree/prebuilts/jdk/jdk21/linux-x86/bin
if [ -x "$kotlinc" ] && [ -f "$classpath" ] && [ -f "$compose" ] && [ -x "$genkotlin" ] && [ -x "$jdk/java" ]; then
    find "$work/patched/src" -name '*.kt' | sort | paste -sd' ' - > "$work/patched-sources.rsp"
    (cd "$tree" && "$genkotlin" --classpath "$classpath" \
        --name packages__apps__PcTerminal__android_common__PcTerminal \
        --out_dir "$work/classes" --srcs "$work/patched-sources.rsp" \
        --out "$work/kotlinc-build.xml") || die 'the kotlinc build file was not generated'
    have=$(tr ' ' '\n' < "$work/kotlinc-build.xml" | grep -c "$work/patched/src/org/lineageos/pcterminal")
    want=$(find "$work/patched/src" -name '*.kt' | wc -l)
    [ "$have" = "$want" ] || die "the build file holds $have of $want patched sources: the compile would judge nothing"
    mkdir -p "$work/classes" "$work/kotlin-home-empty"
    if PATH="$jdk:$PATH" "$kotlinc" \
        -J--add-opens=java.base/java.util=ALL-UNNAMED -J-Xmx8192M \
        -Xsuppress-version-warnings -Xconsistent-data-class-copy-visibility -Xsam-conversions=class \
        -no-stdlib -no-jdk -jvm-target 21 \
        -Xplugin="$compose" \
        -Xbuild-file="$work/kotlinc-build.xml" \
        -kotlin-home "$work/kotlin-home-empty" > "$work/kotlinc.log" 2>&1; then
        have=$(find "$work/classes" -name '*.class' | wc -l)
        [ "$have" -gt 0 ] || die 'the compile produced no class file: nothing was compiled'
        printf 'compile: the %s patched sources compile with the tree kotlinc (rc 0)\n' "$want"
    else
        tail -n 25 "$work/kotlinc.log" >&2
        die 'the patched sources do not compile (the kotlinc rc and the error are above)'
    fi
else
    missing=""
    [ -x "$kotlinc" ] || missing="$missing kotlinc"
    [ -f "$classpath" ] || missing="$missing classpath"
    [ -f "$compose" ] || missing="$missing compose-compiler"
    [ -x "$genkotlin" ] || missing="$missing gen-kotlin-build-file"
    [ -x "$jdk/java" ] || missing="$missing jdk21"
    printf 'compile check: unavailable (%s missing): the first ROM build compiles the patched sources\n' "${missing# }"
fi

# ---- the red runs ---------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
red() { # <label> <expected id> <file> <sed script>
    local label=$1 want=$2 file=$3 expression=$4 copy out status=0
    copy="$work/$label"
    prepare "$copy"
    sed -i "$expression" "$copy/$file"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(printf '%s\n' "$out" | grep '^FAIL' | head -n 3)"
    [ "$(printf '%s\n' "$out" | grep -c '^FAIL ')" = 1 ] || die "$label: more than one check went red"
    printf 'red %s: %s\n' "$label" "$want"
}
red no-tap-counter D1 src/org/lineageos/pcterminal/ui/Mouse.kt '/TapCounter(doubleClickMs, doubleTapSlopPx)/d;/tapCount = taps.count(pressedAtMs, change.position)/d'
red no-slop D2 src/org/lineageos/pcterminal/ui/Mouse.kt '/(last - at).getDistance() <= slopPx/d'
red no-window D3 src/org/lineageos/pcterminal/ui/Mouse.kt '/pressedAtMs - liftedAtMs <= timeoutMs/d'
red no-lift D4 src/org/lineageos/pcterminal/ui/Mouse.kt '/taps.lifted(change.uptimeMillis, started)/d'
red no-view-slop D5 src/org/lineageos/pcterminal/ui/TerminalView.kt '/android.view.ViewConfiguration.get(context).scaledDoubleTapSlop/d'
red no-hold D6 src/org/lineageos/pcterminal/ui/TerminalView.kt '/keyboard.hold()/d'
red no-later D7 src/org/lineageos/pcterminal/ui/TerminalView.kt '/keyboard.showLater(doubleTapMs)/d'
red no-pen-ask D8 src/org/lineageos/pcterminal/ui/TerminalView.kt '/keyboard.show()/d'
red cell-counter-back D9 src/org/lineageos/pcterminal/ui/Mouse.kt '/val count = clicks.count(change.uptimeMillis, findCell(change.position))/d'
red no-supersede D10 src/org/lineageos/pcterminal/ui/SoftKeyboard.kt '/pending?.cancel()/d'
red no-wait D11 src/org/lineageos/pcterminal/ui/SoftKeyboard.kt '/delay(delayMs)/d'
red no-window-param D12 src/org/lineageos/pcterminal/ui/TerminalView.kt '/doubleTapMs: Long,/d'
red no-call-arg D13 src/org/lineageos/pcterminal/ui/TerminalView.kt '/doubleTapMs, onSize,/d'

# ---- a stale patch refused ------------------------------------------------------------------
# The removed line of the patch (the cell counter the gestures reused) is what a stale patch must
# find: corrupt it and the patch no longer applies to the set without itself, as the build would
# refuse it. The red runs above mutated the patch's added lines, only checked on patched sources.
sed 's/| from == null) return/| from == null) return-RED/' \
    "$root/modules/linux/patches/PcTerminal/0024-pcterminal-double-tap-slop.patch" > "$work/stale.patch"
prior=$work/prior
cp -a "$checkout" "$prior"
prior_apply() {
    local patch
    for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
        [ "${patch##*/}" = 0024-pcterminal-double-tap-slop.patch ] && continue
        git -C "$prior" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}
prior_apply
if git -C "$prior" apply --check "$work/stale.patch" >/dev/null 2>&1; then
    die 'a stale double tap patch was accepted'
fi
say() { printf '%s\n' "$*"; }
say 'red: a stale double tap patch no longer applies'

printf '%s\n' 'l68 tests passed'
