#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Check the chroot's pattern in a raw screencap (adb exec-out screencap, no -p).

usage: check-shot.py <capture.raw> [x y width height]

The probe draws four quadrants (red, green / blue, white) and writes the layer
rectangle in its marker file; without the optional rectangle the checker assumes
the layer starts at the origin. It samples the middle of each quadrant and fails
on any mismatch, so a buffer that never reached SurfaceFlinger cannot pass.

The capture is in the panel's colour space, not sRGB: on the Thor, sRGB red
arrives as (234, 51, 35) and green as (117, 251, 76), the exact Display-P3
coordinates of sRGB primaries. A quadrant therefore passes when it holds its
colour: the expected channel is the strongest and bright, the two others are
dark. The values are checked against sRGB first and against that rule second.
"""

import struct
import sys

TOLERANCE = 16
BRIGHT = 200
DARK = 128
QUADRANTS = (
    (0.25, 0.25, (255, 0, 0)),
    (0.75, 0.25, (0, 255, 0)),
    (0.25, 0.75, (0, 0, 255)),
    (0.75, 0.75, (255, 255, 255)),
)


def holds(got, want):
    if all(abs(got[i] - want[i]) <= TOLERANCE for i in range(3)):
        return True
    channels = [i for i in range(3) if want[i] >= BRIGHT]
    dark = [i for i in range(3) if want[i] == 0]
    return (
        all(got[i] >= BRIGHT for i in channels)
        and got[channels[0]] == max(got)
        and all(got[i] <= DARK for i in dark)
    )


def main(argv):
    if len(argv) not in (2, 6):
        print("usage: check-shot.py <capture.raw> [x y width height]", file=sys.stderr)
        return 2
    path = argv[1]
    x0, y0, width, height = (0, 0, 256, 256)
    if len(argv) == 6:
        x0, y0, width, height = (int(value) for value in argv[2:6])
    with open(path, "rb") as handle:
        data = handle.read()
    if len(data) < 16:
        print(
            f"shot: FAIL {path} is shorter than the screencap header", file=sys.stderr
        )
        return 1
    screen_width, screen_height, pixel_format, _dataspace = struct.unpack_from(
        "<4I", data, 0
    )
    if pixel_format not in (1, 2):
        print(f"shot: FAIL unexpected pixel format {pixel_format}", file=sys.stderr)
        return 1
    stride = screen_width * 4
    if len(data) < 16 + stride * screen_height:
        print(
            f"shot: FAIL truncated capture ({len(data)} bytes for {screen_width}x{screen_height})",
            file=sys.stderr,
        )
        return 1
    pixels = data[16:]
    failures = 0
    for fx, fy, want in QUADRANTS:
        x = x0 + int(width * fx)
        y = y0 + int(height * fy)
        if x >= screen_width or y >= screen_height:
            print(
                f"shot: FAIL sample {x},{y} is outside the {screen_width}x{screen_height} display",
                file=sys.stderr,
            )
            return 1
        offset = y * stride + x * 4
        got = tuple(pixels[offset : offset + 3])
        good = holds(got, want)
        print(f"shot: pixel {x},{y} = {got} want {want} {'ok' if good else 'MISMATCH'}")
        if not good:
            failures += 1
    if failures:
        print(
            f"shot: FAIL {failures} quadrant(s) do not show the chroot pattern",
            file=sys.stderr,
        )
        return 1
    print(f"shot: ok {path} ({screen_width}x{screen_height})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
