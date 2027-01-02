#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L70: every string of PcWayland exists in every Android locale.

Usage: check.py <patched PcWayland checkout> <locales.txt> <locales-lineage.txt>

The English source is res/values/strings.xml of the patched checkout. Each locale of the
two lists needs res/values-<locale>/strings.xml with the same translatable keys, the same
format placeholders, no empty value and no key the source does not have. A string marked
translatable="false" (a brand name) must stay out of the translations.
"""

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

PLACEHOLDER = re.compile(r"%(?:\d+\$)?[sd]")


def locales(path: str) -> list[str]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def strings(path: Path) -> tuple[dict[str, str], set[str]]:
    """Translatable strings of a resource file, and the names marked translatable=false."""
    found: dict[str, str] = {}
    fixed: set[str] = set()
    # The files are the translations of the patch set under test, never untrusted input.
    # defusedxml would add a dependency to a test helper for nothing.
    for node in ET.parse(path).getroot().iter("string"):  # nosec B314
        if node.get("translatable") == "false":
            fixed.add(node.get("name", ""))
        else:
            found[node.get("name", "")] = "".join(node.itertext())
    return found, fixed


def main() -> int:
    checkout = Path(sys.argv[1])
    wanted = locales(sys.argv[2]) + locales(sys.argv[3])
    source, fixed = strings(checkout / "res/values/strings.xml")
    failures: list[str] = []
    if not source:
        failures.append("res/values/strings.xml has no translatable string")
    if len(wanted) != len(set(wanted)):
        failures.append("a locale is listed twice")
    for locale in wanted:
        path = checkout / "res" / f"values-{locale}" / "strings.xml"
        if not path.is_file():
            failures.append(f"values-{locale}: strings.xml is missing")
            continue
        try:
            translated, _ = strings(path)
        except ET.ParseError as error:
            failures.append(f"values-{locale}: not well formed: {error}")
            continue
        for key in sorted(set(source) - set(translated)):
            failures.append(f"values-{locale}: missing key {key}")
        for key in sorted(set(translated) - set(source)):
            failures.append(f"values-{locale}: unknown or brand key {key}")
        for key in sorted(set(source) & set(translated)):
            value = translated[key]
            if not value.strip():
                failures.append(f"values-{locale}: {key} is empty")
            elif sorted(PLACEHOLDER.findall(value)) != sorted(
                PLACEHOLDER.findall(source[key])
            ):
                failures.append(
                    f"values-{locale}: {key} placeholders differ from the source"
                )
    for name in sorted(fixed & {k for k in source}):
        failures.append(f"{name} is both translatable and not")
    for line in failures[:40]:
        print(f"FAIL {line}", file=sys.stderr)
    if failures:
        print(f"{len(failures)} failed", file=sys.stderr)
        return 1
    print(
        f"ok {len(wanted)} locales x {len(source)} keys, placeholders equal, none empty"
    )
    return 0


sys.exit(main())
