#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L58: the Linux terminals take the touch gestures Termius taught its users. A finger of the touch
# screen on PcTerminal's terminal view (the shells of every tab, the Android shell and the terminal
# tabs PcWayland opens through RunActivity share it):
#
#   - a double tap (a third quick tap repeats it) sends Tab to the program (it scrolls to the bottom
#     first, like every typing key does); a single tap does not: it goes to the program as before the
#     gestures, to a tracked TUI as a whole click, otherwise it ends as the left button's release did;
#   - a tap never copies: the copy lives in the menu, Android's own clipboard, as every other copy;
#   - a held finger (the view's long-press time, still on its cell) opens the terminal menu where it
#     rests, with Paste first, then Copy and Select all, and the selection the gesture had taken the
#     view from comes back so Copy has it;
#   - a dragged finger still selects (double tap a word, triple a line), the scrollbar still scrolls,
#     the wheel still goes to the program or scrolls back, and every touch still asks for the on
#     screen keyboard: nothing of the input that already worked is given up. A pen keeps the pointer
#     behaviour, and so does a mouse; the menu order changes for the mouse too, paste first.
#
# Fetches the pinned PcTerminal (contract/interfaces.json), applies the module patch set in file
# name order and checks the anchors the gestures patch installs on the patched sources; every check
# is proven to bite by mutating one anchor of a copied checkout, and a stale patch no longer applies
# to the pin, as the build would refuse it. Nothing here starts a container or a device: the anchors
# carry the mechanism, the red runs below carry the bite, the console demo carries the behaviour.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l58-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

python3 -I - "$root/contract/interfaces.json" <<'PY' > "$work/pin.env"
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
read -r terminal_url terminal_pin < "$work/pin.env"
grep -Eq '^[0-9a-f]{40}$' <<< "$terminal_pin" || die "the contract pin is not a commit"
cache=${L58_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l58}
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

checks() { # <target>: the gesture anchors of the patched sources
    local app="$1/src/org/lineageos/pcterminal" failed=0
    [ -f "$app/ui/Mouse.kt" ] && [ -f "$app/ui/TerminalView.kt" ] \
        && [ -f "$app/ui/TerminalViewState.kt" ] && [ -f "$app/ui/TerminalMenu.kt" ] \
        || die "the PcTerminal ui sources are missing"
    has() { # <file> <anchor...>: every anchor is on the file
        local file=$1 anchor
        shift
        for anchor in "$@"; do
            grep -Fq -- "$anchor" "$file" || return 1
        done
    }
    if ! has "$app/ui/Mouse.kt" 'isFinger(change) -> gestures'; then
        printf 'FAIL G1 a finger of the touch screen reaches no gesture target (the route is missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'tapCount >= 2' 'session.sendKey(TerminalKey.TAB, KeyModifiers.NONE)' 'state.scrollToBottom()'; then
        printf 'FAIL G2 a double tap does not send Tab (the tap-count guard, the key or its scroll to the bottom are missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'tappedForProgram' 'program.onPress(MouseButton.LEFT, change, event)' 'program.onRelease(MouseButton.LEFT, change, event)'; then
        printf 'FAIL G3 a single tap does not reach the program as before the gestures (the whole click it (a tracked TUI) receives is missing)\n'
        failed=1
    fi
    if has "$app/ui/TerminalViewState.kt" 'fun copyOf(selection: TextSelection?)' || has "$app/ui/Mouse.kt" 'copyOf('; then
        printf 'FAIL G4 a tap copies again (the copy the old select-tap made came back)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'state.selection = prior' 'state.menuPosition = change.position'; then
        printf 'FAIL G5 a held finger opens no menu over its earlier selection (the restore and the menu position are missing)\n'
        failed=1
    fi
    if ! has "$app/ui/Mouse.kt" 'holdMs >= longPressMs'; then
        printf 'FAIL G6 the long-press window of a still finger is missing\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'viewConfig.longPressTimeoutMillis' 'viewConfig.touchSlop'; then
        printf 'FAIL G7 the view gives no long-press time and touch slop to the handler (the wiring is missing)\n'
        failed=1
    fi
    if ! python3 -I - "$app/ui/TerminalMenu.kt" <<'PY'
import sys
src = open(sys.argv[1], encoding="utf-8").read()
paste = src.find("MenuEntry(R.string.menu_paste, R.string.keys_paste")
copy = src.find("MenuEntry(R.string.menu_copy, R.string.keys_copy")
select = src.find("MenuEntry(R.string.menu_select_all, R.string.keys_select_all")
sys.exit(0 if 0 <= paste < copy < select else 1)
PY
    then
        printf 'FAIL G8 the terminal menu does not open with Paste first, then Copy and Select all\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'keyboard.show()'; then
        printf 'FAIL G9 a touch of the terminal no longer asks for the on-screen keyboard\n'
        failed=1
    fi
    if ! has "$app/ui/TerminalView.kt" 'TerminalScrollbar(state, version, Modifier.align(Alignment.CenterEnd))' \
        || ! has "$app/ui/Mouse.kt" 'WheelUse(::isForProgram, ::sendWheel)'; then
        printf 'FAIL G10 the scroll back is gone (the scrollbar or the wheel uses are missing)\n'
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf '%s\n' 'ok G1 a finger brings the Termius gestures to the terminal view (the route)'
    printf '%s\n' 'ok G2 a double tap sends Tab and scrolls to the bottom first'
    printf '%s\n' 'ok G3 a single tap reaches the program as before the gestures (a tracked TUI receives the whole click)'
    printf '%s\n' 'ok G4 no tap copies (the copy lives in the menu alone)'
    printf '%s\n' 'ok G5 a held finger opens the menu over its earlier selection'
    printf '%s\n' 'ok G6 the long-press window of a still finger'
    printf '%s\n' 'ok G7 the view wires its long-press time and its touch slop'
    printf '%s\n' 'ok G8 the menu opens with Paste first, then Copy and Select all'
    printf '%s\n' 'ok G9 a touch of the terminal still asks for the on-screen keyboard'
    printf '%s\n' 'ok G10 the scrollbar and the wheel still scroll'
    printf '%s\n' '10 checks, 0 failed'
}

# ---- the patched pin ------------------------------------------------------------------------
prepare "$work/patched"
out=$(checks "$work/patched") || { printf '%s\n' "$out" >&2; die 'a check fails on the patched pin'; }
grep -Eq '^10 checks, 0 failed$' <<< "$out" || die "unexpected summary: $out"
printf '%s\n' "$out"
printf 'pin: PcTerminal %s\n' "$terminal_pin"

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
red no-route G1 src/org/lineageos/pcterminal/ui/Mouse.kt '/isFinger(change) -> gestures/d'
red no-double-tap G2 src/org/lineageos/pcterminal/ui/Mouse.kt '/tapCount >= 2/d'
red no-program-click G3 src/org/lineageos/pcterminal/ui/Mouse.kt '/program.onPress(MouseButton.LEFT, change, event)/d'
red copy-back G4 src/org/lineageos/pcterminal/ui/TerminalViewState.kt 's/^    fun paste() {$/    fun copyOf(selection: TextSelection?) { }\n&/'
red no-restore G5 src/org/lineageos/pcterminal/ui/Mouse.kt '/state.selection = prior/d'
red no-longpress G6 src/org/lineageos/pcterminal/ui/Mouse.kt '/holdMs >= longPressMs/d'
red no-view-config G7 src/org/lineageos/pcterminal/ui/TerminalView.kt '/viewConfig.longPressTimeoutMillis/d'
red paste-not-first G8 src/org/lineageos/pcterminal/ui/TerminalMenu.kt '/MenuEntry(R.string.menu_paste, R.string.keys_paste/d'
red no-keyboard G9 src/org/lineageos/pcterminal/ui/TerminalView.kt '/keyboard.show()/d'
red no-scrollbar G10 src/org/lineageos/pcterminal/ui/TerminalView.kt '/TerminalScrollbar(state, version, Modifier.align(Alignment.CenterEnd))/d'

# ---- a stale patch refused ------------------------------------------------------------------
# The removed line of the patch (the old route) is what a stale patch must find on the pin: corrupt
# it and the patch no longer applies, as the build would refuse it. The red runs above mutated the
# patch's added lines, which are only checked on the patched sources.
sed 's/if (held.isEmpty()) target = if (isForProgram(event)) program else selection/if (held.isEmpty()) target = if (isForProgram(event)) program else selection-RED/' "$root/modules/linux/patches/PcTerminal/0018-pcterminal-termius-touch-gestures.patch" > "$work/stale.patch"
if git -C "$checkout" apply --check "$work/stale.patch" >/dev/null 2>&1; then
    die 'a stale gestures patch was accepted'
fi
say() { printf '%s\n' "$*"; }
say 'red: a stale gestures patch no longer applies'

printf '%s\n' 'l58 tests passed'
