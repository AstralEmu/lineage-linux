#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L59: the framework and the publisher agree on the icon slots of the entries.

A launcher reads the icon of an entry from the resource id of its activity info
(IconProvider.loadPackageIcon), never from the shortcut bitmap. The framework
therefore gives each entry the id of a slot resource of PcWayland, found by name,
and PcWayland fills that resource with the app's icon through a fabricated
overlay on its own package. The two sides share three facts, checked here on the
two patched sources so that neither can drift:

- the shortcut extras key that carries the slot;
- the name of the slot resource, and its type;
- the number of slot resources the publisher ships equals its declared capacity.

    slots_cross.py <patched frameworks/base> <patched PcWayland>
"""

import re
import sys
from pathlib import Path


def fail(message: str) -> int:
    print(f"FAIL: {message}")
    return 1


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    fw, pc = Path(sys.argv[1]), Path(sys.argv[2])
    slot = (
        fw / "services/core/java/com/android/server/pm/LinuxAppIconSlot.java"
    ).read_text(encoding="utf-8")
    kotlin = (pc / "core/src/org/lineageos/pcwayland/core/IconSlots.kt").read_text(
        encoding="utf-8"
    )

    fw_key = re.search(r'EXTRA = "([^"]+)"', slot)
    pc_key = re.search(r'EXTRA_ICON_SLOT = "([^"]+)"', kotlin)
    if not fw_key or not pc_key or fw_key.group(1) != pc_key.group(1):
        return fail(
            "the extras key of the slot differs between the framework and the publisher"
        )

    fw_prefix = re.search(r'RESOURCE_PREFIX = "([^"]+)"', slot)
    pc_name = re.search(
        r'fun resourceName\(slot: Int\): String = "([^"$]+)\$slot"', kotlin
    )
    if not fw_prefix or not pc_name or fw_prefix.group(1) != pc_name.group(1):
        return fail(
            "the slot resource name differs between the framework and the publisher"
        )

    fw_type = re.search(r'RESOURCE_TYPE = "([^"]+)"', slot)
    if not fw_type:
        return fail("the framework names no resource type")
    prefix, kind = fw_prefix.group(1), fw_type.group(1)
    shipped = sorted((pc / "res" / kind).glob(f"{prefix}*.xml"))
    declared = re.search(
        r'<integer name="linux_app_icon_slots">(\d+)</integer>',
        (pc / "res/values/linux_app_slots.xml").read_text(encoding="utf-8"),
    )
    if not declared:
        return fail("the publisher declares no slot capacity")
    count = int(declared.group(1))
    names = {path.stem for path in shipped}
    want = {f"{prefix}{n}" for n in range(count)}
    if names != want:
        return fail(
            f"the publisher ships {len(names)} slot resources, its capacity is {count}"
            f" (missing {sorted(want - names)[:3]}, extra {sorted(names - want)[:3]})"
        )
    print(f"slots: ok ({count} slot resources, key {fw_key.group(1)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
