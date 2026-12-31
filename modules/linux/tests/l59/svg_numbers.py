#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L59: the SVG icon of an app renders - a transform reads its numbers by the
number grammar the browsers render.

The console measured (ROM 1798644116): Discover published with its real name and
a generic tile although the container ships the icon at
/usr/share/icons/hicolor/scalable/apps/plasmadiscover.svg - a breeze-style SVG
whose group says translate(-384.57-499.8): one token under a separator split,
dropped, the drawing outside the 48x48 view box, a blank bitmap. The grammar of
core/SvgGeometry.kt - numbersOf, the same regex the path parser uses - reads the
sign as the start of the next number:

    svg_numbers.py <patched PcWayland checkout>

runs the shipped strings through that grammar, refuses a grammar that loses a
pair, and refuses the old separator split that cannot read them.
"""

import re
import sys
from pathlib import Path

CASES = (
    ("translate(-384.57-499.8)", ("-384.57", "-499.8")),
    ("matrix(1.125 0 0 1-51.07 0)", ("1.125", "0", "0", "1", "-51.07", "0")),
)


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(sys.argv[1])
    text = (root / "core/src/org/lineageos/pcwayland/core/SvgGeometry.kt").read_text(
        encoding="utf-8"
    )
    found = re.search(r'private val NUMBER = Regex\("([^"]+)"\)', text)
    if not found:
        print("FAIL numbers: SvgGeometry.kt carries no transform number grammar")
        return 1
    grammar = re.compile(found.group(1))
    failed = 0
    for item, expected in CASES:
        got = tuple(m.group(0) for m in grammar.finditer(item))
        if got != expected:
            print(
                f"FAIL numbers: {item!r}: the grammar reads {got!r}, the browsers read {expected!r}"
            )
            failed += 1
        old = item.replace(",", " ").split()
        if not [t for t in old if not is_number(t)]:
            print(
                f"FAIL numbers: {item!r} bites nobody: the separator split reads it as numbers"
            )
            failed += 1
    if failed:
        return 1
    print("ok numbers: the shipped strings read as the browsers read them")
    return 0


def is_number(token):
    body = token[1:] if token[:1] in ("+", "-") else token
    return body != "" and body.replace(".", "", 1).isdigit()


if __name__ == "__main__":
    sys.exit(main())
