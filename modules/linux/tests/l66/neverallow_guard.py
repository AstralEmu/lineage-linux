#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The neverallow guard of the platform patches.

Compares the neverallow statements and the m4 define() macro bodies of the
composed platform policy with the pinned platform policy. A difference the
documented-exemptions file does not name means a patch edited a neverallow of
the platform, which this module refuses: every platform piece of the sepolicy
keeps its own guards, and a carveout weakens them for every domain behind it.
The statements sit in private/ and public/ only, the files tests/l18/build.sh
feeds to m4, so the frozen prebuilts and the microdroid policy never enter
this check.

usage: neverallow_guard.py <composed> <pin> <exemptions-file>
"""

import pathlib
import re
import sys

STATEMENT = re.compile(r"\bneverallow(?:xperm)?\b.*?;", re.DOTALL)


def clean(text):
    """Without # comments, line-trimmed, empty-line runs collapsed."""
    kept = []
    for line in text.splitlines():
        line = re.sub(r"#.*", "", line).strip()
        if line or (kept and kept[-1]):
            kept.append(line)
    return kept


def statements(text):
    """The neverallow and neverallowxperm statements (multiline, to the first ;)."""
    return [
        " ".join(m.group(0).split()) for m in STATEMENT.finditer("\n".join(clean(text)))
    ]


def defines(text):
    """The m4 define() macro bodies, from the define( line to the closing line."""
    close = chr(125) + chr(39) + ")"  # \x60}\x27)
    lines = clean(text)
    out, i = [], 0
    while i < len(lines):
        if not lines[i].startswith("define("):
            i += 1
            continue
        body = [lines[i]]
        while i + 1 < len(lines) and lines[i].strip() != close:
            i += 1
            body.append(lines[i])
        if body[-1].strip() != close:
            body.append(lines[i])
        out.append(" ".join(" ".join(body).split()))
        i += 1
    return out


def units(root):
    """The neverallow statements and define() bodies of an extracted policy tree."""
    found = {}
    for where in ("private", "public"):
        base = pathlib.Path(root) / where
        if not base.is_dir():
            continue
        for p in sorted(base.glob("*.te")):
            text = p.read_text()
            for s in statements(text) + defines(text):
                found.setdefault(s, []).append(str(p.relative_to(root)))
    return found


def entries(path):
    """The documented exemptions: every entry is patch, before and after."""
    out, entry = [], {}
    for line in pathlib.Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("patch:") and entry:
            out.append(entry)
            entry = {}
            entry["patch"] = line[len("patch:") :].strip()
            continue
        if line.startswith(("patch:", "before:", "after:")):
            entry[line.split(":", 1)[0].strip()] = line.split(":", 1)[1].strip()
        elif entry:
            out.append(entry)
            entry = {}
    if entry:
        out.append(entry)
    return out


def refuse(kind, texts):
    for text in texts:
        print(f"{kind}: {text[:200]}")
    return 1


def main():
    composed, pin, exemptions = sys.argv[1], sys.argv[2], sys.argv[3]
    co, up = units(composed), units(pin)
    added = sorted(set(co) - set(up))
    removed = sorted(set(up) - set(co))
    documented, exercised, bad = entries(exemptions), set(), 0
    for entry in documented:
        before, after = entry.get("before"), entry.get("after")
        if not before or not after:
            bad = (
                refuse(
                    "exemption entry without before/after", [entry.get("patch", "?")]
                )
                or bad
            )
            continue
        if before not in removed or after not in added:
            bad = refuse("stale exemption entry", [entry.get("patch", "?")]) or bad
            continue
        exercised.add(after)
    for text in added:
        if text not in exercised:
            bad = refuse("neverallow edit (no documented exemption)", [text]) or bad
    for text in removed:
        if not any(
            e.get("before") == text and e.get("after") in added for e in documented
        ):
            bad = refuse("neverallow removal (no documented exemption)", [text]) or bad
    if bad:
        print(
            "the platform patches edit the neverallows beyond the documented exemptions"
        )
    return bad


if __name__ == "__main__":
    sys.exit(main())
