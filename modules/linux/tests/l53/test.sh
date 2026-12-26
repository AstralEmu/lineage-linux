#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L53: PcTerminal fits the Thor bottom panel (1240x1080).
#
# On the Thor's bottom screen (display 1, 1240x1080 at 320 dpi: a 620x540 dp window) the upstream
# layout breaks three ways. The picker keeps its four actions in one flat Row measured child after
# child: with the pinned labels the four OutlinedButtons of the Material defaults measure 616.9 dp
# in the 556 dp the page still has, so the last one is measured with 68.35 dp left, is clamped to
# the Material minimum width of 58 dp and gets 10 dp for its text: "Android shell" wraps one letter
# per line. The theme makes both system bars transparent, and the window is laid out edge-to-edge
# (console cfaedd4: the MainActivity frame is [0,0][1240,1080] with a 56 px status bar on top), and
# nothing consumes the status bar or the taskbar insets: the top action icons draw into them. With
# the soft keyboard open, nothing consumes the ime inset either (adjustResize answers nothing for
# an edge-to-edge window; the console saw the keyboard cover rows 498..1080 of this panel): the
# newest cells of the terminal, the prompt, stay behind the keyboard while the visible top of the
# buffer is empty. The bottom-panel patch fixes all three: the root column pads by the safeDrawing
# insets (the system bars and the keyboard; they are zeros on the freeform PC windows, so the
# upstream look is kept there) and the picker actions wrap in a FlowRow, like the buttons of the
# manage page already do.
#
# Fetches the pinned PcTerminal (contract/interfaces.json), applies the module patch set in
# file-name order and checks the anchors the fix installs on the patched sources; every check is
# proven to bite by mutating one anchor of a copied checkout. Nothing here starts a container or
# a device, and nothing here measures a rendered layout: the anchors carry the mechanism, the red
# runs below carry the bite.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l53-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }

python3 -I - "$root/contract/interfaces.json" <<'PY' > "$work/pin.env"
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
read -r terminal_url terminal_pin < "$work/pin.env"
grep -Eq "^[0-9a-f]{40}$" <<< "$terminal_pin" || die "the contract pin is not a commit"
cache=${L53_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l53}
checkout=${cache}/PcTerminal
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "$terminal_url" "$terminal_pin"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "$terminal_pin" ] || die "${checkout} is not at the pin ${terminal_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] || die "${checkout}: the pin checkout is modified"

prepare() { # <destination>: the pin with the module patch set applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$checkout" "$dest"
    for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
        git -C "$dest" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

checks() { # <target>: the three bottom-panel anchors of the patched sources
    local app="$1/src/org/lineageos/pcterminal" failed=0
    [ -f "$app/ui/TerminalApp.kt" ] && [ -f "$app/ui/ContainerPages.kt" ] \
        || die "the PcTerminal ui sources are missing"
    if ! python3 -I - "$app/ui/ContainerPages.kt" <<'PY'
import sys
src = open(sys.argv[1], encoding="utf-8").read()
i = src.find("FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {")
sys.exit(0 if i != -1 and "viewModel::showInstall" in src[i:i + 200] else 1)
PY
    then
        printf "FAIL S1 the picker action Row still starves its last button (no wrapping FlowRow before the actions)\n"
        failed=1
    fi
    grep -Fq -- 'Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {' "$app/ui/TerminalApp.kt" \
        || { printf "FAIL S2 the window keeps drawing under the status bar and the taskbar (no safeDrawing pad on the root column)\n"; failed=1; }
    if ! grep -Fq -- 'import androidx.compose.foundation.layout.safeDrawing' "$app/ui/TerminalApp.kt" \
        || ! grep -Fq -- 'import androidx.compose.foundation.layout.windowInsetsPadding' "$app/ui/TerminalApp.kt" \
        || ! grep -Fq -- 'import androidx.compose.foundation.layout.WindowInsets' "$app/ui/TerminalApp.kt"; then
        printf "FAIL S3 the safeDrawing pad is not wired (the WindowInsets, safeDrawing and windowInsetsPadding imports are missing)\n"
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "ok S1 the picker actions wrap, the last button keeps its width (FlowRow)"
    printf "%s\n" "ok S2 the root column pads off the status bar, the taskbar and the keyboard (safeDrawing)"
    printf "%s\n" "ok S3 the insets the pad consumes are wired (the three layout imports)"
    printf "%s\n" "3 checks, 0 failed"
}

# ---- the patched pin -----------------------------------------------------------------------
prepare "$work/patched"
out=$(checks "$work/patched") || { printf "%s\n" "$out" >&2; die "a check fails on the patched pin"; }
grep -Eq "^3 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
printf "%s\n" "$out"
printf "pin: PcTerminal %s\n" "$terminal_pin"

# ---- the red runs -------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
red() { # <label> <expected id> <file> <sed script>
    local label=$1 want=$2 file=$3 expression=$4 copy out status=0
    copy="$work/$label"
    prepare "$copy"
    sed -i "$expression" "$copy/$file"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(printf "%s\n" "$out" | grep '^FAIL' | head -n 3)"
    [ "$(printf "%s\n" "$out" | grep -c '^FAIL ')" = 1 ] || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-wrap S1 src/org/lineageos/pcterminal/ui/ContainerPages.kt \
    '/^            FlowRow(horizontalArrangement = Arrangement\.spacedBy(8\.dp)) {$/d'
red no-insets-pad S2 src/org/lineageos/pcterminal/ui/TerminalApp.kt \
    '/Column(Modifier\.fillMaxSize()\.windowInsetsPadding(WindowInsets\.safeDrawing))/d'
red no-insets-imports S3 src/org/lineageos/pcterminal/ui/TerminalApp.kt \
    '/^import androidx\.compose\.foundation\.layout\.safeDrawing$/d'

printf "%s\n" "l53 tests passed"
