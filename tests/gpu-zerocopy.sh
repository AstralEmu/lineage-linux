#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Host tests of the L2 zero-copy probe: the wire protocol, the screenshot checker,
# the chroot producer on a software Vulkan driver, and the Android probe build
# when a synced tree is present. The device run is gpu/zerocopy/run-device.sh.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
zerocopy=$root/gpu/zerocopy
work=$(mktemp -d "${TMPDIR:-/tmp}/l2-zerocopy.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

command -v shellcheck >/dev/null || die "shellcheck is required"
shellcheck "$zerocopy"/*.sh "$zerocopy"/consumer/build.sh "$0"

command -v cc >/dev/null || die "a C compiler is required"
cc -std=c11 -O2 -Wall -Wextra -Werror "$zerocopy/wire.c" "$root/tests/zerocopy/wire_test.c" \
    -o "$work/wire_test"
# The chroot launcher the probe and the rootfs setup share. It only uses Linux
# calls, so the host toolchain compiles it; a broken flag or header fails here.
cc -std=c11 -O2 -Wall -Wextra -Werror -c "$zerocopy/consumer/chroot-exec.c" -o "$work/chroot-exec.o" \
    || die "the shared chroot launcher does not compile"
"$work/wire_test" > "$work/wire.log" || die "wire tests failed"
grep -qx 'wire tests passed' "$work/wire.log" || die "wire tests printed no verdict"

command -v python3 >/dev/null || die "python3 is required"
python3 - "$work/good.raw" "$work/bad.raw" "$work/p3.raw" <<'PY'
import struct
import sys

width, height = 1920, 1080
quadrants = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255))
# What the Thor's Display-P3 panel reports for the sRGB primaries: the values
# measured on the console (sRGB red -> 234,51,35; green -> 117,251,76).
p3 = ((234, 51, 35), (117, 251, 76), (0, 0, 245), (255, 255, 255))


def rows(colours, corrupt):
    padding = bytes((width - 256) * 4)
    pixels = bytearray()
    for y in range(256):
        row = bytearray(256 * 4)
        for x in range(256):
            index = (2 if y >= 128 else 0) + (1 if x >= 128 else 0)
            colour = colours[index]
            if corrupt and index == 1:
                colour = (0, 0, 0)
            row[x * 4:x * 4 + 4] = bytes((*colour, 255))
        pixels += row + padding
    return bytes(pixels)


for path, colours, corrupt in ((sys.argv[1], quadrants, False), (sys.argv[2], quadrants, True),
                               (sys.argv[3], p3, False)):
    with open(path, "wb") as out:
        out.write(struct.pack("<4I", width, height, 1, 0))
        out.write(rows(colours, corrupt))
        out.write(bytes((height - 256) * width * 4))
PY
python3 "$zerocopy/check-shot.py" "$work/good.raw" > "$work/good.log" \
    || die "the checker refused a capture that shows the pattern"
grep -qx "shot: ok $work/good.raw (1920x1080)" "$work/good.log" || die "the checker printed no verdict"
# The layer rectangle form, as run-device.sh passes it from the probe marker.
python3 "$zerocopy/check-shot.py" "$work/good.raw" 0 0 256 256 > "$work/rect.log" \
    || die "the checker refused the layer rectangle form"
grep -qx "shot: ok $work/good.raw (1920x1080)" "$work/rect.log" || die "no verdict for the rectangle form"
# A capture in the panel colour space holds the same pattern.
python3 "$zerocopy/check-shot.py" "$work/p3.raw" 0 0 256 256 > "$work/p3.log" \
    || die "the checker refused a Display-P3 capture of the pattern"
if python3 "$zerocopy/check-shot.py" "$work/bad.raw" > "$work/bad.log" 2>&1; then
    die "the checker accepted a capture without the pattern"
fi
grep -q 'MISMATCH' "$work/bad.log" || die "the checker did not name the wrong quadrant"

image=localhost/lineage-linux-gpu-test
podman build -q --build-arg "IMAGE=${L1_IMAGE:-docker.io/library/debian:stable-slim}" \
    -t "$image" -f "$root/tests/Containerfile" "$root/tests" >/dev/null
podman run --rm --network none -v "$zerocopy:/src:ro,z" -v "$work:/work:z" "$image" \
    sh -c 'cc -std=c11 -O2 -Wall -Wextra -Werror /src/producer.c /src/wire.c -o /work/l2-producer -lvulkan' \
    || die "the producer does not compile"
podman run --rm --network none -v "$work:/work:z" "$image" /work/l2-producer selftest > "$work/selftest.log" \
    || die "the producer selftest failed (see above)"
grep -qx 'producer: selftest ok' "$work/selftest.log" || die "the selftest printed no verdict"
grep -q '^producer: driver=' "$work/selftest.log" || die "the selftest printed no capability line"
if podman run --rm --network none -v "$work:/work:z" "$image" /work/l2-producer bogus > "$work/usage.log" 2>&1; then
    die "an unknown mode was accepted"
fi
grep -q 'unknown mode' "$work/usage.log" || die "the wrong refusal for an unknown mode"

home=${ASTRALOID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/astraloid}
tree=${TREE:-$home/tree}
if [ -d "$tree/prebuilts" ]; then
    TREE=$tree bash "$zerocopy/consumer/build.sh" "$work/android" > "$work/android.log" \
        || die "the Android probe does not build"
    [ -s "$work/android/libl2probe.so" ] || die "the JNI library was not built"
    [ -s "$work/android/l2probe.jar" ] || die "the Java probe was not built"
else
    printf 'not run (no synced tree at %s): the Android probe build\n' "$tree"
fi

echo "gpu zerocopy tests passed"
