#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L9: touch, keyboard, gamepad and the second screen reach the container.
#
# Fetches the pinned PcTerminal and PcWayland checkouts (contract/interfaces.json), applies the
# patch sets of this repository as the build does, and proves the four input paths:
#
#   - the contract: every interface of the chain is at its pin (tools/check_contract.py, the L9-*
#     entries of the contract);
#   - keyboard and touch at the compositor: the pinned native tests test_wl_input and test_keymap,
#     built by native/Makefile, and modules/linux/tests/l9/test_wl_touch.cc, which drives the seat the way
#     WaylandView feeds it from Android's MotionEvents and reads what a real wl_touch client gets
#     (the harness binds wl_touch through modules/linux/patches/PcWayland/0004);
#   - the gamepad: modules/linux/tests/l9/test_hostdev.c drives the pinned containerd's hostdev.c over a fake
#     sysfs, /dev and container mount table, and checks that a controller's event and joystick
#     nodes are attached to a running container and detached with the switch;
#   - the second screen: modules/linux/tests/l9/LaunchDisplaysTest.kt drives the pinned LaunchDisplays.kt, the
#     memory that opens a Linux window on the display its app was launched from.
#
# Each check of ours is proven to bite: a mutated copy of the code under test must fail exactly it.
#
# Tools: cc, c++ and the wayland/xkbcommon development files on the host, and the tree's kotlinc
# with JUnit (ANDROID_BUILD_TOP, default ~/.cache/linux-android/tree). A leg whose tools the host
# lacks runs in modules/linux/tests/Containerfile.l9 through podman; without podman the run stops and says
# which tool is missing (nothing is skipped).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l9-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

# ---- the pins ------------------------------------------------------------------------------
read -r pt_url pt_pin pw_url pw_pin < <(python3 -I - "$root/contract/interfaces.json" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
print(*(sources[name][key] for name in ("PcTerminal", "PcWayland") for key in ("url", "commit")))
PY
)
[ -n "${pt_url:-}" ] && [ -n "${pw_url:-}" ] || die 'the contract has no PcTerminal/PcWayland pin'
for pin in "${pt_pin}" "${pw_pin}"; do
    grep -Eq '^[0-9a-f]{40}$' <<<"${pin}" || die "the contract pin '${pin}' is not a commit"
done
cache=${L9_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l9}
fetch() { # <name> <url> <pin>: the checkout, at its pin
    local checkout=${cache}/$1
    if [ ! -d "${checkout}/.git" ]; then
        mkdir -p "${checkout}"
        git -C "${checkout}" init -q
        git -C "${checkout}" fetch -q --depth 1 "$2" "$3"
        git -C "${checkout}" checkout -q FETCH_HEAD
    fi
    [ "$(git -C "${checkout}" rev-parse HEAD)" = "$3" ] || die "${checkout} is not at the pin $3"
    printf '%s\n' "${checkout}"
}
pt=$(fetch PcTerminal "${pt_url}" "${pt_pin}")
pw=$(fetch PcWayland "${pw_url}" "${pw_pin}")

# ---- the tools -----------------------------------------------------------------------------
image=localhost/lineage-linux-l9-test
built=
container() { # <command...>: the same command in modules/linux/tests/Containerfile.l9
    command -v podman >/dev/null || die "this host lacks the tools of an L9 leg and podman is not installed for modules/linux/tests/Containerfile.l9"
    if [ -z "${built}" ]; then
        podman build -q -t "${image}" -f "$root/modules/linux/tests/Containerfile.l9" "$root/modules/linux/tests" >/dev/null \
            || die 'modules/linux/tests/Containerfile.l9 does not build'
        built=1
    fi
    podman run --rm --network none --userns=keep-id -v "$root:/repo:ro,z" -v "${work}:/work:z" -w /work \
        "${image}" sh -c "$*"
}
TOP=${ANDROID_BUILD_TOP:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android/tree}
tree_kotlin() {
    [ -x "${TOP}/external/kotlinc/bin/kotlinc" ] \
        && [ -f "${TOP}/prebuilts/devtools/tools/lib/junit-4.12.jar" ] \
        && [ -f "${TOP}/prebuilts/devtools/tools/lib/hamcrest-core-1.3.jar" ]
}
host_native() {
    pkg-config --exists wayland-server wayland-client xkbcommon 2>/dev/null \
        && command -v wayland-scanner >/dev/null && command -v c++ >/dev/null
}

# ---- 1. the contract -----------------------------------------------------------------------
python3 -I "$root/tools/check_contract.py" upstream --cache "${cache}" \
    || die 'the contract does not hold at the pins'
say "contract: the input interfaces hold at PcTerminal ${pt_pin} and PcWayland ${pw_pin}"

# ---- 2. the production sources -------------------------------------------------------------
patched() { # <checkout> <destination> <source>
    cp -a "$1" "$2"
    for patch in "$root"/modules/linux/patches/"$3"/*.patch; do
        git -C "$2" apply --check "$patch" || die "$(basename "$patch") does not apply to the pin"
        git -C "$2" apply "$patch"
    done
}
patched "${pt}" "${work}/PcTerminal" PcTerminal
patched "${pw}" "${work}/PcWayland" PcWayland
say "patched: $(find "$root/modules/linux/patches/PcTerminal" -name '*.patch' | wc -l) + $(find "$root/modules/linux/patches/PcWayland" -name '*.patch' | wc -l) patch(es) on the pins"

# ---- 3. keyboard and touch at the compositor ------------------------------------------------
native_build() { # <tree>: the three native input tests, run
    local tree=$1
    cp "${here}/test_wl_touch.cc" "${tree}/native/tests/test_wl_touch.cc"
    make -C "${tree}/native" -j"$(nproc 2>/dev/null || echo 2)" \
        build/test_wl_input build/test_keymap build/test_wl_touch >/dev/null || return 1
    "${tree}/native/build/test_wl_input" && "${tree}/native/build/test_keymap" \
        && "${tree}/native/build/test_wl_touch"
}
if host_native; then
    out=$(native_build "${work}/PcWayland") || die 'the native input tests failed'
else
    jobs=$(nproc 2>/dev/null || echo 2)
    out=$(container "cp /repo/modules/linux/tests/l9/test_wl_touch.cc /work/PcWayland/native/tests/ &&
        make -C /work/PcWayland/native -j${jobs} build/test_wl_input build/test_keymap build/test_wl_touch >/dev/null &&
        /work/PcWayland/native/build/test_wl_input && /work/PcWayland/native/build/test_keymap &&
        /work/PcWayland/native/build/test_wl_touch") || die 'the native input tests failed in modules/linux/tests/Containerfile.l9'
fi
for want in focusSendsEnterAndKeysCarryModifiers lettersFollowShiftAndCapsLock \
    fingersReachWlTouchInTheSurfaceSLogicalCoordinates aClientWithoutWlTouchGetsThePointer; do
    grep -Fq "ok   ${want}" <<<"${out}" || die "the check '${want}' did not run"
done
[ "$(grep -c '^FAIL' <<<"${out}")" = 0 ] || die "a native input check failed: $(grep '^FAIL' <<<"${out}" | head -n 3)"
say "keyboard and touch: $(grep -c '^ok' <<<"${out}") checks at the wl_seat"

# ---- 4. the gamepad reaches a running container ---------------------------------------------
gamepad_build() { # <patched PcTerminal> <binary>
    cc -O1 -g -Wall -Wextra -Werror -std=gnu11 -I"$1/containerd/src" -o "$2" \
        "${here}/test_hostdev.c" "$1/containerd/src/hostdev.c" "$1/containerd/src/switches.c" \
        "$1/containerd/src/json.c"
}
if gamepad_build "${work}/PcTerminal" "${work}/test_hostdev"; then
    out=$("${work}/test_hostdev") || die 'the gamepad checks failed'
else
    out=$(container 'cc -O1 -g -Wall -Wextra -Werror -std=gnu11 -I/work/PcTerminal/containerd/src \
        -o /work/test_hostdev /repo/modules/linux/tests/l9/test_hostdev.c /work/PcTerminal/containerd/src/hostdev.c \
        /work/PcTerminal/containerd/src/switches.c /work/PcTerminal/containerd/src/json.c &&
        /work/test_hostdev') || die 'the gamepad checks failed in modules/linux/tests/Containerfile.l9'
fi
[ "$(grep -c '^ok' <<<"${out}")" = 8 ] || die "expected 8 gamepad checks: ${out}"
say "gamepad: $(printf '%s\n' "${out}" | tail -n 1)"

# ---- 5. the second screen opens its window on its display -----------------------------------
launch="${work}/PcWayland/core/src/org/lineageos/pcwayland/core/LaunchDisplays.kt"
# LaunchDisplays uses kotlin.collections.ArrayDeque (Kotlin 1.4), which the distribution's compiler
# does not have: the leg runs with the tree's kotlinc and JUnit, and says so when there is no tree.
launch_checks=
if tree_kotlin; then
    junit=${TOP}/prebuilts/devtools/tools/lib/junit-4.12.jar
    hamcrest=${TOP}/prebuilts/devtools/tools/lib/hamcrest-core-1.3.jar
    "${TOP}/external/kotlinc/bin/kotlinc" -nowarn -cp "${junit}:${hamcrest}" -d "${work}/kout" \
        "${launch}" "${here}/LaunchDisplaysTest.kt" >/dev/null || die 'the launch display test does not compile'
    out=$(java -cp "${work}/kout:${junit}:${hamcrest}:${TOP}/external/kotlinc/lib/kotlin-stdlib.jar" \
        org.junit.runner.JUnitCore org.lineageos.pcwayland.core.LaunchDisplaysTest) \
        || die 'the launch display checks failed'
    grep -Fq 'OK (7 tests)' <<<"${out}" || die "the launch display checks did not all pass: ${out}"
    launch_checks=1
    say 'second screen: 7 checks on LaunchDisplays'
else
    say "second screen: NOT RUN, no synced tree at ${TOP} (set ANDROID_BUILD_TOP to a synced tree)"
fi

# ---- 6. the checks bite ---------------------------------------------------------------------
# 6a. A controller the button range no longer recognises: the gamepad checks must go red.
cp -a "${work}/PcTerminal" "${work}/red-gamepad"
sed -i 's/#define BTN_GAMEPAD_LAST 0x13fu/#define BTN_GAMEPAD_LAST 0x120u/' \
    "${work}/red-gamepad/containerd/src/hostdev.c"
grep -Fq 'BTN_GAMEPAD_LAST 0x120u' "${work}/red-gamepad/containerd/src/hostdev.c" \
    || die 'the red copy still recognises every controller button'
gamepad_build "${work}/red-gamepad" "${work}/test_hostdev_red" || die 'the red gamepad test does not build'
if red=$("${work}/test_hostdev_red" 2>&1); then die 'the gamepad checks pass with the controller buttons cut'; fi
grep -Fq 'FAIL G1 ' <<<"${red}" || die "the red gamepad run failed on another check: ${red}"
say 'red: the controller button range (G1)'

# 6b. The compositor no longer sends wl_touch.down: the touch checks must go red.
cp -a "${work}/PcWayland" "${work}/red-touch"
sed -i '/    sendTouchDown(added, hit, timeMs);/d' "${work}/red-touch/native/wl/seat.cc"
grep -Fq 'sendTouchDown(added, hit, timeMs);' "${work}/red-touch/native/wl/seat.cc" \
    && die 'the red copy still sends the touch down'
cp "${here}/test_wl_touch.cc" "${work}/red-touch/native/tests/test_wl_touch.cc"
if host_native; then
    make -C "${work}/red-touch/native" -j"$(nproc 2>/dev/null || echo 2)" build/test_wl_touch >/dev/null \
        || die 'the red touch test does not build'
    if red=$("${work}/red-touch/native/build/test_wl_touch" 2>&1); then
        die 'the touch checks pass without wl_touch.down'
    fi
else
    jobs=$(nproc 2>/dev/null || echo 2)
    container "make -C /work/red-touch/native -j${jobs} build/test_wl_touch >/dev/null" \
        || die 'the red touch test does not build in modules/linux/tests/Containerfile.l9'
    if red=$(container '/work/red-touch/native/build/test_wl_touch' 2>&1); then
        die 'the touch checks pass without wl_touch.down'
    fi
fi
grep -Fq 'FAIL fingersReachWlTouchInTheSurfaceSLogicalCoordinates' <<<"${red}" \
    || die "the red touch run failed on another check: ${red}"
say 'red: the wl_touch down event'

# 6c. A launch is never forgotten: the second-screen checks must go red.
if [ -n "${launch_checks}" ]; then
mkdir -p "${work}/red-launch"
sed 's/nowMs - it.atMs > ttlMs/false/' "${launch}" > "${work}/red-launch/LaunchDisplays.kt"
cmp -s "${launch}" "${work}/red-launch/LaunchDisplays.kt" && die 'the red launch copy was not changed'
"${TOP}/external/kotlinc/bin/kotlinc" -nowarn -cp "${junit}:${hamcrest}" -d "${work}/red-launch/out" \
    "${work}/red-launch/LaunchDisplays.kt" "${here}/LaunchDisplaysTest.kt" >/dev/null \
    || die 'the red launch test does not build'
if red=$(java -cp "${work}/red-launch/out:${junit}:${hamcrest}:${TOP}/external/kotlinc/lib/kotlin-stdlib.jar" \
        org.junit.runner.JUnitCore org.lineageos.pcwayland.core.LaunchDisplaysTest 2>&1); then
    die 'the launch checks pass when a launch is never forgotten'
fi
grep -Fq 'aLaunchPastItsTtlIsForgotten' <<<"${red}" \
    || die "the red launch run failed on another check: ${red}"
say 'red: the launch TTL'
fi

say 'l9 tests passed'
