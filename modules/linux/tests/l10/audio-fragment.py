#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Write the PipeWire fragment pc-containerd puts in a container, from its source.

build_audio_conf (containerd/src/session.c) formats the AUDIO_MODULES template with the
container's name and the audio folder as the container sees it, and pc-containerd writes
the result to /etc/pipewire/pipewire.conf.d/pc-android.conf before it starts PipeWire.
This script reads that template out of the pinned checkout and writes the same file, so
the test judges the daemon's own text instead of a copy that could drift from it.

Usage: audio-fragment.py <session.c> <container> <container audio dir> <output>

The template is a fixed shape: adjacent string literals, with AUDIO_OUT_SUFFIX and
AUDIO_IN_SUFFIX between them. Anything else is refused rather than guessed at.
"""

import pathlib
import re
import sys

START = "static const char AUDIO_MODULES[] ="
END = "static void build_audio_conf"
PIECES = re.compile(r'"((?:[^"\\]|\\.)*)"|AUDIO_(OUT|IN)_SUFFIX')
SUFFIX = {"OUT": ".out", "IN": ".in"}


def unescape(text):
    """The C escapes this template uses; a longer escape is refused."""
    out, index = [], 0
    while index < len(text):
        char = text[index]
        if char != "\\":
            out.append(char)
            index += 1
            continue
        next_char = text[index + 1] if index + 1 < len(text) else ""
        if next_char not in ('"', "\\", "n", "t"):
            raise SystemExit("audio-fragment: unsupported escape \\" + next_char)
        out.append({"n": "\n", "t": "\t"}.get(next_char, next_char))
        index += 2
    return "".join(out)


def main(argv):
    if len(argv) != 5:
        raise SystemExit("usage: audio-fragment.py <session.c> <container> <dir> <out>")
    source = pathlib.Path(argv[1]).read_text(encoding="utf-8")
    try:
        block = source[source.index(START) : source.index(END)]
    except ValueError:
        raise SystemExit("audio-fragment: " + START + " is gone from " + argv[1])
    parts = []
    for match in PIECES.finditer(block):
        if match.group(1) is not None:
            parts.append(unescape(match.group(1)))
        else:
            parts.append(SUFFIX[match.group(2)])
    template = "".join(parts)
    if template.count("%s") != 4:
        raise SystemExit(
            "audio-fragment: the template no longer takes two paths and two names"
        )
    text = template % (argv[3], argv[2], argv[3], argv[2])
    path = pathlib.Path(argv[4])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
