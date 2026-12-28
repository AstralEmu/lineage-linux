#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L8: PcWayland full screen on arm64, the wl_shm path, no freeform.
#
# Fetches the pinned PcWayland checkout (contract/interfaces.json), applies
# modules/linux/patches/PcWayland/*.patch in sorted order, and judges the result two ways:
#   - native: builds the compositor's host tests and runs the shell suite; the
#     new checks pass, and the same suite fails once the dmabuf gate is removed
#     (the test bites);
#   - Kotlin: the windowing paths read the freeform feature at runtime and set no
#     launch bounds without it, so no device is named anywhere.
# The host toolchain is used when it has the wayland headers; otherwise the
# container of modules/linux/tests/Containerfile.l8 builds and runs the same commands.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l8-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# The pin, and its checkout in the cache (like tools/check_contract.py's upstream mode).
read -r url commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die "the contract has no PcWayland pin"
cache=${L8_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l8}/PcWayland
if [ ! -d "$cache/.git" ]; then
    mkdir -p "$cache"
    git -C "$cache" init -q
    git -C "$cache" fetch -q --depth 1 "$url" "$commit"
    git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"

# A scratch copy: the patches are applied here, the cache stays at the pin.
cp -a "$cache" "$work/pcwayland"
git -C "$work/pcwayland" checkout -q -- .
for patch in "$root"/modules/linux/patches/PcWayland/*.patch; do
    git -C "$work/pcwayland" apply --check "$patch" || die "$(basename "$patch") does not apply to the pin"
    git -C "$work/pcwayland" apply "$patch"
done

# The Kotlin side: freeform is asked of the system, never assumed.
k=$work/pcwayland/src/org/lineageos/pcwayland
grep -Fq 'FEATURE_FREEFORM_WINDOW_MANAGEMENT' "$k/Freeform.kt" || die "Freeform.kt does not read the system feature"
grep -Fq 'Freeform.isSupported' "$k/TaskBounds.kt" || die "TaskBounds does not ask Freeform"
# An Activity's field initializers run before it is attached to a context: asking there throws.
grep -Fq 'val isFreeform by lazy { Freeform.isSupported(activity) }' "$k/TaskBounds.kt" \
    || die "TaskBounds asks the package manager while the Activity is being constructed"
grep -Fq 'Freeform.isSupported' "$k/WindowHub.kt" || die "WindowHub does not ask Freeform"
python3 - "$k" <<'PY' || exit 1
import pathlib, re, sys
home = pathlib.Path(sys.argv[1])
hub = (home / "WindowHub.kt").read_text(encoding="utf-8")
# Every setLaunchBounds call sits behind the freeform test: no bounds on a task that has none.
open_ = hub.index("private fun open(")
guard = hub.index("if (isFreeform) {", open_)
assert guard < hub.index("setLaunchBounds", open_), "a launch sets bounds before asking the device"
over = hub.index("private fun openOver(")
guard = hub.index("if (isFreeform) {", over)
assert guard < hub.index("setLaunchBounds", over), "a dialog sets bounds before asking the device"
assert hub.count("setLaunchBounds") == 2, "a launch bounds call was added outside open()/openOver()"
bounds = (home / "TaskBounds.kt").read_text(encoding="utf-8")
move = bounds.index("fun moveTo(")
assert bounds.index("if (!isFreeform)", move) < bounds.index("moveTaskTo", move), \
    "moveTo reaches moveTaskTo without asking the device"
device = re.compile(r"\b(odin2?thor|thor)\b", re.IGNORECASE)
for source in home.rglob("*.kt"):
    found = device.search(source.read_text(encoding="utf-8"))
    assert not found, f"{source.name}: a device name is hardcoded ({found.group(0)})"
print("kotlin: ok")
PY

# The native side, on the host or in the container.
if pkg-config --exists wayland-server wayland-client xkbcommon 2>/dev/null \
        && command -v wayland-scanner >/dev/null && command -v c++ >/dev/null; then
    run_native() { make -C "$1/native" -j"$(nproc 2>/dev/null || echo 2)" build/test_wl_shell >/dev/null; "$1/native/build/test_wl_shell"; }
else
    image=localhost/lineage-linux-l8-test
    podman build -q --build-arg "IMAGE=${L8_IMAGE:-docker.io/library/debian:stable-slim}" \
        -t "$image" -f "$root/modules/linux/tests/Containerfile.l8" "$root/modules/linux/tests" >/dev/null
    run_native() {
        podman run --rm --network none -v "$1:/src:ro,z" -v "$work:/work:z" -w /src "$image" \
            sh -c 'rm -rf /work/tree && cp -a /src /work/tree && cd /work/tree && make -j"$(nproc)" build/test_wl_shell >/dev/null && ./build/test_wl_shell'
    }
fi

out=$(run_native "$work/pcwayland") || die "the shell suite failed on the patched sources: $out"
grep -Fq 'ok   linuxDmabufIsOfferedOnlyWhenAsked' <<<"$out" || die "the wl_shm-only check did not run"
grep -Fq 'ok   askedLinuxDmabufIsOffered' <<<"$out" || die "the opt-in dmabuf check did not run"
[ "$(grep -c '^FAIL' <<<"$out")" = 0 ] || die "the shell suite reported a failure: $out"

# The same suite without the gate: the new check must go red (the test bites).
cp -a "$work/pcwayland" "$work/red"
sed -i 's|if (config_.isDmabufOffered) dmabuf_ = std::make_unique<Dmabuf>(\*this);|dmabuf_ = std::make_unique<Dmabuf>(*this);|' \
    "$work/red/native/wl/server.cc"
if grep -Fq 'isDmabufOffered) dmabuf_' "$work/red/native/wl/server.cc"; then
    die "the gate was not removed from the red copy"
fi
if red=$(run_native "$work/red" 2>&1); then
    die "the shell suite passed without the dmabuf gate: the new check does not bite"
fi
grep -Fq 'FAIL linuxDmabufIsOfferedOnlyWhenAsked' <<<"$red" || die "the red run failed on something else: $red"

echo "l8 tests passed"
