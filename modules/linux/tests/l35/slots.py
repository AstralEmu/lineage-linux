#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L35: every Linux-app launcher slot is hidden until a Linux app owns it.

Reads the patched PcWayland checkout (its pin with modules/linux/patches/PcWayland
applied in file-name order, as the ROM builds it) and reports one line per check,
"ok <id> <what>" or "FAIL <id> <what>: <reason>", so a red run can name the check
that had to bite. Nothing here starts a container, a compositor or a device: every
check is a fact of the patched sources.

  check.py <PcWayland checkout>
"""

import sys
from collections.abc import Callable
from pathlib import Path

CHECKS: list[tuple[str, str, Callable[..., list[str] | None]]] = []


def check(ident, what):
    def register(fn):
        CHECKS.append((ident, what, fn))
        return fn

    return register


class App:
    def __init__(self, root):
        self.root = Path(root)

    def need(self, rel, *needles):
        """(text, missing needles): the file, and every needle that is not in it."""
        path = self.root / rel
        if not path.is_file():
            return None, [f"{rel} is missing"]
        text = path.read_text(encoding="utf-8")
        return text, [n for n in needles if n not in text]


SHORTCUT_SYNC = "src/org/lineageos/pcwayland/ShortcutSync.kt"


@check(
    "S1", "the sync sees every holder the manifest declares, the disabled ones included"
)
def s1(app):
    _, missing = app.need(
        SHORTCUT_SYNC,
        "PackageManager.MATCH_DISABLED_COMPONENTS",
        "queryIntentActivities(launcher, PackageManager.MATCH_DISABLED_COMPONENTS)",
        "it.startsWith(HOLDER_PREFIX)",
    )
    return missing


@check("S2", "the sync turns the holders no shortcut uses off")
def s2(app):
    _, missing = app.need(
        SHORTCUT_SYNC,
        "if (group.isEmpty()) PackageManager.COMPONENT_ENABLED_STATE_DISABLED",
        "setComponentEnabledSetting(component, state, PackageManager.DONT_KILL_APP)",
        "getComponentEnabledSetting(component) == state",
    )
    return missing


@check("S3", "AppsActivity, the screen that opens the containers, keeps its state")
def s3(app):
    _, missing = app.need(
        SHORTCUT_SYNC,
        "if (host == APPS_ACTIVITY) continue",
        "val component = ComponentName(context, host)",
    )
    return missing


@check(
    "S4",
    "the slots are kept in step on every sync, before the shortcuts-only dedup returns",
)
def s4(app):
    text, missing = app.need(
        SHORTCUT_SYNC,
        "        syncHosts(hosts, groups)",
        "val groups = plan.byHost(shortcuts.maxShortcutCountPerActivity, hosts.size)",
    )
    if missing is not None:
        return missing
    start = text.find("private fun publish(")
    call = text.find("        syncHosts(hosts, groups)")
    dedup = text.find("if (plan.isSameAs(published)")
    if 0 <= start < call < dedup:
        return None
    return ["syncHosts must answer the plan before the dedup return reaches it"]


@check("S5", "a used slot keeps its own name and icon, on a holder the state keeps on")
def s5(app):
    _, missing = app.need(
        SHORTCUT_SYNC,
        "else PackageManager.COMPONENT_ENABLED_STATE_ENABLED",
        ".setShortLabel(shortcut.label)",
        ".setLongLabel(shortcut.label)",
        ".setIcon(catalog.iconFor(shortcut))",
    )
    return missing


def main(argv=None):
    args = argv[1:] if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("usage: check.py <PcWayland checkout>", file=sys.stderr)
        return 2
    app = App(args[0])
    count, failed, lines = 0, 0, []
    for ident, what, fn in CHECKS:
        try:
            missing = fn(app)
        except (OSError, UnicodeDecodeError) as error:
            missing = [repr(error)]
        count += 1
        if missing:
            failed += 1
            lines.append(f"FAIL {ident} {what} {'; '.join(missing)}")
        else:
            lines.append(f"ok {ident} {what}")
    lines.append(f"{count} checks, {failed} failed")
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
