#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L65: no empty LinuxApps slot reaches a launcher.

A launcher lists the launcher activities of a package (no launcher change):
PcWayland's holder aliases (LinuxApps1..39) are the shortcut slots, and with
the manifest shipping them enabled, every alias no shortcut used showed as a
plain "Linux apps" icon with no app behind it (L65). The check reads the
patched PcWayland: the manifest ships the aliases disabled, every sync walks
every holder (the plan gives a group to the slots the shortcuts fill and to
none of the rest, so the zip prefix covered only the first hosts), the
AppActivity fallback stays on, and the sync still reads the holders with
MATCH_DISABLED_COMPONENTS, so a holder turned off stays reachable and gets
its slot back when an app owns it again.

  check.py <PcWayland checkout with the patch set applied>
"""

import itertools
import re
import sys
from collections.abc import Callable
from pathlib import Path
from xml.parsers import expat

A = "{http://schemas.android.com/apk/res/android}"
WAYLAND = "src/org/lineageos/pcwayland"
SHORTCUT_SYNC = WAYLAND + "/ShortcutSync.kt"
CHECKS: list[tuple[str, str, Callable[..., list[str] | None]]] = []


def check(ident, what):
    def register(fn):
        CHECKS.append((ident, what, fn))
        return fn

    return register


class App:
    def __init__(self, root):
        self.root = Path(root)
        self.files = {}

    def read(self, rel):
        if rel not in self.files:
            path = self.root / rel
            self.files[rel] = (
                path.read_text(encoding="utf-8") if path.is_file() else None
            )
        return self.files[rel]

    def need(self, rel, *needles):
        """(text, missing): the file, and every needle that is not in it."""
        text = self.read(rel)
        if text is None:
            return None, [f"{rel} is missing"]
        return text, [n for n in needles if n not in text]


class Node:
    """One XML element of a manifest, read with expat (no ElementTree on the input)."""

    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = attrs
        self.children = []

    def get(self, name):
        return self.attrs.get(name)

    def iter(self, tag):
        if self.tag == tag:
            yield self
        for child in self.children:
            yield from child.iter(tag)


def parse_xml(path):
    """The root Node of an XML file."""
    root = Node("#document", {})
    stack = [root]
    # Namespaced names come out as "uri}local"; the checks look them up as
    # "{uri}local".
    parser = expat.ParserCreate(namespace_separator="}")

    def start(tag, attrs):
        node = Node(tag, {("{" + k if "}" in k else k): v for k, v in attrs.items()})
        stack[-1].children.append(node)
        stack.append(node)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _tag: stack.pop()
    parser.Parse(Path(path).read_bytes(), True)
    return root


def slot_aliases(w):
    """The LinuxApps<n> alias elements of the manifest, in file order."""
    return [
        element
        for element in parse_xml(w.root / "AndroidManifest.xml").iter("activity-alias")
        if element.get(A + "targetActivity") == ".AppsActivity"
        and re.fullmatch(r"\.LinuxApps\d+", element.get(A + "name") or "")
    ]


@check("A", "every sync walks every holder, owned or not")
def a(w):
    text, missing = w.need(
        SHORTCUT_SYNC,
        "for (i in hosts.indices)",
        "val host = hosts[i]",
        "val owned = groups.getOrNull(i).orEmpty()",
        "getComponentEnabledSetting(component) == state",
        "setComponentEnabledSetting(component, state, PackageManager.DONT_KILL_APP)",
    )
    if "hosts.zip(groups)" in text:
        missing.append("syncHosts pairs only the zip prefix of the hosts")
    return missing


@check("C", "a holder turned off stays a reachable host")
def c(w):
    _, missing = w.need(
        SHORTCUT_SYNC,
        "queryIntentActivities(launcher, PackageManager.MATCH_DISABLED_COMPONENTS)",
        ".filter { it == APPS_ACTIVITY || it.startsWith(HOLDER_PREFIX) }",
        "names.sortedBy { it.removePrefix(HOLDER_PREFIX).toIntOrNull() ?: 0 }",
    )
    return missing


@check("B", "the manifest ships the slot aliases disabled")
def b(w):
    aliases = slot_aliases(w)
    if len(aliases) != 39:
        return [f"{len(aliases)} LinuxApps aliases, the slots are 39"]
    loose = [
        element.get(A + "name")
        for element in aliases
        if element.get(A + "enabled") != "false"
    ]
    return loose and [f"{' '.join(loose)} ships enabled"] or None


FALLBACK = ".AppsActivity"
HOLDER = ".LinuxApps"


@check("D", "AppsActivity stays on as the fallback list")
def d(w):
    base = [
        element
        for element in parse_xml(w.root / "AndroidManifest.xml").iter("activity")
        if element.get(A + "name") in (FALLBACK,)
    ]
    if not base:
        return [f"no {FALLBACK} activity in the manifest"]
    failures = []
    if base[0].get(A + "enabled") == "false":
        failures.append("AppsActivity is disabled")
    if base[0].get(A + "exported") != "true":
        failures.append("AppsActivity is not exported")
    return failures or None


@check("E", "the README states the slots ship disabled")
def e(w):
    _, missing = w.need("README.md", "aliases disabled", "walks every holder")
    return missing


@check("F", "the ShortcutSync class envelope survives the patch set")
def f(w):
    text = w.read(SHORTCUT_SYNC)
    if text is None:
        return [f"{SHORTCUT_SYNC} is missing"]
    lines = text.splitlines()
    failures = []
    for close, nxt in itertools.pairwise(lines):
        if close == "    }" and nxt == "    }":
            failures.append(
                "two '    }' lines in a row close the class early "
                "(no standalone kotlinc in this environment: the ROM build stays the compile)"
            )
            break
    last = lines[-1] if lines else ""
    if last != "}":
        failures.append(f"the file does not end with the class close: {last!r}")
    return failures or None


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    wayland = App(argv[1])
    failures = 0
    for ident, what, fn in CHECKS:
        try:
            problems = fn(wayland) or []
        except (expat.ExpatError, OSError) as error:
            problems = [repr(error)]
        if problems:
            failures += 1
            print(f"FAIL {ident} {what}: {'; '.join(problems)}")
        else:
            print(f"ok {ident} {what}")
    print(f"{len(CHECKS)} checks, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
