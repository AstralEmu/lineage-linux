#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Host tests of the render check, on a software Vulkan driver in a container of
# the device's distribution. The device run is gpu/run-on-device.sh.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l1-gpu.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

shellcheck "$root"/gpu/*.sh "$0"

# The namespace helper is freestanding aarch64 code: it has no library to link,
# so the host cross-build is its compile check.
if command -v clang >/dev/null 2>&1; then
    clang --target=aarch64-linux-gnu -ffreestanding -nostdlib -static -O2 \
        -fno-stack-protector -fuse-ld=lld -Wall -Wextra -Werror \
        -o "$work/mountns" "$root/gpu/mountns.c"
    case $(file -b "$work/mountns") in
        *aarch64*) ;;
        *) die "mountns is not an aarch64 binary" ;;
    esac
fi
engine=
for candidate in podman docker; do
    command -v "$candidate" >/dev/null && { engine=$candidate; break; }
done
[ -n "$engine" ] || die "podman or docker is required"
# The test runs natively: the arm64 variant of the same tag may be in the store
# for gpu/run-on-device.sh, and the build must not pick it up.
case $(uname -m) in
    x86_64) platform=amd64 ;;
    aarch64) platform=arm64 ;;
    *) die "unsupported host architecture: $(uname -m)" ;;
esac
image=localhost/lineage-linux-gpu-test
"$engine" build -q --platform "linux/$platform" --build-arg "IMAGE=${L1_IMAGE:-docker.io/library/debian:stable-slim}" \
    -t "$image" -f "$root/tests/Containerfile" "$root/tests" >/dev/null
in_box() { "$engine" run --rm --network none -v "$root/gpu:/src:ro,z" -v "$work:/work:z" "$image" "$@"; }

in_box sh /src/build-and-run.sh /work > "$work/log"
grep -qx 'render: ok' "$work/log" || die "no successful render"
[ "$(head -n 2 "$work/render.ppm" | tail -n 1)" = '256 256' ] || die "bad image header"
if in_box /work/vk-offscreen /work/vert.spv /work/frag.spv /work/x.ppm no-such-driver > "$work/log" 2>&1; then
    die "an absent driver was accepted"
fi
grep -q 'no device with the requested driver' "$work/log" || die "wrong refusal"
if L1_DEVICE_DIR=/data bash "$root/gpu/run-on-device.sh" --clean > "$work/log" 2>&1; then
    die "an unsafe device directory was accepted"
fi
grep -q 'L1_DEVICE_DIR must be' "$work/log" || die "wrong refusal"
echo "gpu tests passed"
