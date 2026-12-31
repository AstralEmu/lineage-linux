#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L14: the Adreno zero-copy importer of the compositor.
#
# Fetches the pinned PcWayland checkout (contract/interfaces.json), applies
# modules/linux/patches/PcWayland/*.patch in sorted order, and judges the result four ways:
#   - policy: the host test of core/vulkan_copy.cc (which buffers the GPU takes,
#     which it refuses and why), and the same test red once one rule is removed
#     (the test bites);
#   - wiring: a dmabuf goes through presentDmabuf, the copy runs once per client
#     frame, and the VkFormat numbers of the policy file are the driver's;
#   - Android: the three android/ sources compile with the tree's clang against
#     the tree's Vulkan, hardware_buffer and surface_control headers, -Werror;
#   - documentation: README says how the importer works and stays gated.
# The console run that produces the pixels is gpu/zerocopy/run-device.sh (L2).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l14-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
have() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in ${1##*/}"; }

# The pin, and its checkout in the cache (like tools/check_contract.py's upstream mode).
read -r url commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die "the contract has no PcWayland pin"
cache=${L14_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l14}/PcWayland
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
p=$work/pcwayland/native

command -v c++ >/dev/null || die "a C++ compiler is required"
run_policy() { # <tree>
    c++ -std=c++20 -O1 -g -Wall -Wextra -Werror -Wno-missing-field-initializers -I"$1/native" \
        "$1/native/core/vulkan_copy.cc" "$1/native/core/formats.cc" "$1/native/tests/test_vulkan_copy.cc" \
        -o "$work/test_vulkan_copy" && "$work/test_vulkan_copy"
}
out=$(run_policy "$work/pcwayland") || die "the importer policy tests failed: $out"
grep -Fq 'ok   argbAndXrgbAreBgra' <<<"$out" || die "the format table check did not run"
grep -Fq 'ok   aTiledBufferIsRefused' <<<"$out" || die "the modifier check did not run"
grep -Fq 'ok   aStrideNarrowerThanThePictureIsRefused' <<<"$out" || die "the stride check did not run"
[ "$(grep -c '^FAIL' <<<"$out")" = 0 ] || die "the policy suite reported a failure: $out"

# The same suite with one rule gone: the check that guards it must go red.
cp -a "$work/pcwayland" "$work/red"
python3 - "$work/red/native/core/vulkan_copy.cc" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
rule = "if (plane.stride % info->bytesPerPixel != 0 || plane.stride < rowBytes) {"
assert rule in text, "the stride rule moved: update this test with it"
# Still reads rowBytes, so the red copy compiles: only the rule goes.
text = text.replace(rule, "if (rowBytes == 0 && plane.stride == 0) {", 1)
open(path, "w", encoding="utf-8").write(text)
PY
if red=$(run_policy "$work/red" 2>&1); then
    die "the policy suite passed without the stride rule: the check does not bite"
fi
grep -Fq 'FAIL aStrideThatIsNotWholePixelsIsRefused' <<<"$red" \
    || die "the red run failed on something else: $red"
grep -Fq 'FAIL aStrideNarrowerThanThePictureIsRefused' <<<"$red" \
    || die "the red run did not fail on the narrow stride: $red"

# The wiring: every dmabuf goes through the presentation, which wraps or copies.
have "$p/android/presenter.cc" 'presentDmabuf(*buffer, bufferIds_)' "presenter"
if grep -Fq 'importDmabuf(*buffer' "$p/android/presenter.cc"; then
    die "presenter still imports directly: the copy fallback would never run"
fi
have "$p/android/importer.cc" 'planVulkanCopy(buffer.dmabuf(), &why)' "importer fallback"
have "$p/android/importer.cc" 'target_->copy(fence)' "importer per-frame copy"
have "$p/android/importer.cc" 'AHardwareBuffer_allocate' "importer gralloc-owned target"
have "$p/android/vulkan_copy.cc" 'static_assert(kVkFormatB8g8r8a8Unorm == VK_FORMAT_B8G8R8A8_UNORM)' "VkFormat check"
have "$p/android/vulkan_copy.cc" 'VK_IMAGE_TILING_LINEAR' "linear import"
have "$p/android/vulkan_copy.cc" 'VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT' "dma-buf handle"
if grep -Fq 'VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT' "$p"/android/vulkan_copy.cc; then
    die "OPAQUE_FD is used: the Adreno driver refuses it (L2, l2probe.c)"
fi
# The copy waits for the client's GPU work before it reads the dma-buf.
have "$p/android/importer.cc" 'exportReadFence(source_)' "client fence"
have "$p/android/vulkan_copy.cc" 'vkWaitForFences' "copy completion"

# The zero-copy offer stays behind the property: no device name is baked in.
have "$p/wl/server.h" 'bool isDmabufOffered = false' "dmabuf gate"
have "$work/pcwayland/src/org/lineageos/pcwayland/DmabufOffer.kt" 'ro.pcwayland.dmabuf_import' "property"
python3 - "$work/pcwayland/src" <<'PY' || exit 1
import pathlib, re, sys
device = re.compile(r"\b(odin2?thor|thor)\b", re.IGNORECASE)
for source in pathlib.Path(sys.argv[1]).rglob("*.kt"):
    found = device.search(source.read_text(encoding="utf-8"))
    assert not found, f"{source.name}: a device name is hardcoded ({found.group(0)})"
print("kotlin: ok")
PY

# The README says how the importer works and that it stays gated.
have "$work/pcwayland/README.md" 'ro.pcwayland.dmabuf_import' "README gate"
have "$work/pcwayland/README.md" 'VK_EXT_image_drm_format_modifier' "README modifier limit"

# The Android sources compile with the tree's own clang and headers.
linux_android_home=${LINUX_ANDROID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android}
tree=${TREE:-$linux_android_home/tree}
clang=
shopt -s nullglob
candidates=("$tree"/prebuilts/clang/host/linux-x86/clang-*/bin/clang++)
shopt -u nullglob
if [ ${#candidates[@]} -gt 0 ]; then
    clang=$(printf '%s\n' "${candidates[@]}" | sort -V | tail -n 1)
fi
sysroot=$tree/out/soong/ndk/sysroot
if [ -n "$clang" ] && [ -d "$sysroot/usr/include/vulkan" ] && command -v wayland-scanner >/dev/null; then
    gen=$work/gen
    mkdir -p "$gen"
    for xml in "$work"/pcwayland/protocol/*.xml "$tree/external/wayland/protocol/wayland.xml"; do
        [ -f "$xml" ] || continue
        wayland-scanner server-header "$xml" "$gen/$(basename "$xml" .xml)-server-protocol.h"
    done
    for src in android/vulkan_copy.cc android/importer.cc android/presenter.cc; do
        "$clang" --target=aarch64-linux-android36 "--sysroot=$sysroot" -nostdinc++ \
            -isystem "$tree/external/libcxx/include" -DVK_USE_PLATFORM_ANDROID_KHR \
            -std=c++20 -fsyntax-only -Wall -Wextra -Werror -Wno-missing-field-initializers \
            -Wno-unused-parameter -I "$p" -I "$gen" \
            -isystem "$tree/frameworks/native/include" \
            -isystem "$tree/frameworks/native/libs/nativewindow/include" \
            -isystem "$tree/frameworks/native/libs/nativebase/include" \
            -isystem "$tree/frameworks/native/libs/arect/include" \
            -isystem "$tree/frameworks/native/opengl/include" \
            -isystem "$tree/system/core/libcutils/include" \
            -isystem "$tree/system/logging/liblog/include" \
            -isystem "$tree/system/core/libsync/include" \
            -isystem "$tree/external/minigbm/cros_gralloc" \
            -isystem "$tree/external/wayland/src" \
            -isystem "$tree/external/libxkbcommon/include" \
            "$p/$src" || die "$src does not compile against the tree headers"
    done
    printf 'android: the three sources typecheck against %s\n' "${clang%/bin/clang++}"
else
    printf 'not run (no synced tree, NDK sysroot or wayland-scanner): the Android typecheck\n'
fi

echo "l14 tests passed"
