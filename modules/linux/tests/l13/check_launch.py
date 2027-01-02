#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L13: a Linux app starts from its Android launcher icon.

Reads the two patched apps (the pin plus modules/linux/patches in file-name order,
what the ROM will carry) and reports one line per check, "ok <id> <what>" or
"FAIL <id> <what>: <reason>", so a red run can name the check that had to bite.
Every step from the tap to the window is a fact of the source here: the tap itself,
the launcher entry and the task identity are L11's; the interface values they agree
on are the contract's (contract/interfaces.json, tools/check_contract.py). Nothing
here starts a container, a compositor or a device: the device is the M1 itself.

  check.py <PcWayland checkout> <PcTerminal checkout>    (both patched)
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


WAYLAND = "src/org/lineageos/pcwayland"
LAUNCH = WAYLAND + "/LaunchActivity.kt"
SERVICE = WAYLAND + "/CompositorService.kt"
DAEMON = WAYLAND + "/DaemonConnection.kt"
ENV = "core/src/org/lineageos/pcwayland/core/Launch.kt"
HUB = WAYLAND + "/WindowHub.kt"
INSTALLER = "src/org/lineageos/pcterminal/Installer.kt"
ARCH = "core/src/org/lineageos/pcterminal/core/DeviceArch.kt"
RUNTIME = "containerd/src/runtime.c"
SYSOPS = "containerd/src/sysops_linux.c"
TERM_MANIFEST = "AndroidManifest.xml"


@check("D1", "the tap asks the daemon to run the app of the shortcut")
def d1(w, t):
    _, missing = w.need(
        LAUNCH,
        "val shortcut = AppCatalog(context).find(shortcutId) ?: return",
        "val commands = DesktopExec.commandsOf(shortcut.app, actionId, files)",
        "(context.applicationContext as WaylandApp).windows.expectLaunchOn(shortcut.id, it)",
        "Thread { commands.forEach { run(context, shortcut, it) } }.start()",
        "client.start(shortcut.app.container, findDnsServers(context), findVpnNetwork(context))",
        "client.exec(shortcut.app.container, argv, Launch.environment(), shortcut.app.workDir)",
    )
    return missing


@check("D2", "the compositor serves before the app is asked, on the daemon's socket")
def d2(w, t):
    _, missing = w.need(
        LAUNCH,
        "if (!app.ensureCompositor()) return@withClient null",
        "askNetworkPolicy(context)",
    )
    missing += w.need(
        SERVICE,
        "DaemonConnection.withClient { it.containers() }",
        "if (app.ensureCompositor()) startFifos()",
    )[1]
    missing += w.need(
        DAEMON,
        'private const val SOCKET = "pc-containerd"',
        "socket.connect(LocalSocketAddress(SOCKET, LocalSocketAddress.Namespace.RESERVED))",
    )[1]
    missing += t.need(
        "containerd/pc-containerd.rc",
        "socket pc-containerd stream 0666 root system",
    )[1]
    return missing


@check("D3", "the app's environment names the compositor socket the container serves")
def d3(w, t):
    _, missing = w.need(
        ENV,
        '"WAYLAND_DISPLAY" to "/run/pc-wayland/wayland-0"',
        '"DISPLAY" to ":0"',
        '"GDK_BACKEND" to "wayland,x11"',
    )
    missing += t.need(
        RUNTIME,
        '{ "WAYLAND_DISPLAY", "/run/pc-wayland/wayland-0" },',
    )[1]
    return missing


@check(
    "D4",
    "the mapped window becomes a task on the launch display, full screen without freeform",
)
def d4(w, t):
    text, missing = w.need(
        HUB,
        "override fun onWindowMapped(window: Int, title: String, appId: String, parent: Int, width: Int, height: Int, isSelfDecorated: Boolean) {",
        "open(window, record)",
        "val launchDisplay = if (parent == null) takeLaunchDisplay(record) else null",
        "launchDisplay?.let(options::setLaunchDisplayId)",
        "val launched = launches.take(AppCatalog(context).linuxAppOf(record.appId)",
    )
    if missing:
        return missing
    if text is None:
        return ["WindowHub.kt is missing"]
    bounds = text.index("WindowPlacement.launchBounds")
    guard = text.rfind("if (isFreeform)", 0, bounds)
    return (
        None
        if guard != -1
        else ["the launch bounds are set without asking the device (Freeform)"]
    )


@check("D5", "the installed image is the device's architecture, arm64 on the Thor")
def d5(w, t):
    _, missing = t.need(
        INSTALLER,
        "abis: List<String> = Build.SUPPORTED_ABIS.toList()",
        'DeviceArch.of(abis) ?: throw IOException("no distro image for the device\'s ABIs: $abis")',
        "ImageIndex.parse(readText(ImageIndex.INDEX_URL), arch)",
    )
    missing += t.need(
        ARCH,
        '"arm64-v8a" to "arm64"',
        '"x86_64" to "amd64"',
        "IMAGE_ARCH[it]",
    )[1]
    return missing


@check("D6", "a terminal app is asked of PcTerminal's RUN path, with its argv")
def d6(w, t):
    _, missing = w.need(
        LAUNCH,
        "if (shortcut.app.isTerminal) return commands.forEach { openInTerminal(context, shortcut, it, displayId) }",
        "val intent = Intent(ACTION_RUN)",
        ".putExtra(EXTRA_CONTAINER, shortcut.app.container)",
        ".putExtra(EXTRA_ARGV, argv.toTypedArray())",
        ".putExtra(EXTRA_CWD, shortcut.app.workDir)",
        "context.startActivity(intent, options)",
    )
    missing += w.need(
        "AndroidManifest.xml",
        '<uses-permission android:name="org.lineageos.pcterminal.permission.RUN" />',
        '<category android:name="android.intent.category.LAUNCHER" />',
    )[1]
    missing += t.need(
        TERM_MANIFEST,
        'android:name="org.lineageos.pcterminal.permission.RUN"',
        'android:protectionLevel="signature"',
    )[1]
    manifest = t.read(TERM_MANIFEST) or ""
    alias = next(
        (
            block
            for block in manifest.split("<activity-alias")
            if ".RunActivity" in block[:120]
        ),
        "",
    )
    if not alias or "org.lineageos.pcterminal.permission.RUN" not in alias[:600]:
        missing.append(
            ".RunActivity is not an exported alias behind the RUN permission"
        )
    return missing


@check(
    "D7",
    "the tap's exec runs the app on the container's own pty, its master kept by the daemon",
)
def d7(w, t):
    _, missing = t.need(
        SYSOPS,
        "long command_start_time(const char *proc, int pid)",
        "static void keep_pty(const char *proc, int master, int answer)",
        "tail += 3;",
        "while (command_start_time(proc, pid) == start)",
        "run_entering_child(env, spec, slave, keep, answer[0], answer[1], status[1], report[1])",
        "keep = *pty;",
    )
    return missing


@check(
    "D8",
    "the compositor process is persistent, so the app freezer never freezes a connected client's server",
)
def d8(w, t):
    text, missing = w.need("AndroidManifest.xml")
    if missing or text is None:
        return missing
    application = text.split("<application", 1)[-1].split(">", 1)[0]
    if 'android:persistent="true"' not in application:
        return ["the <application> element does not carry android:persistent=true"]
    return []


# The order of the arguments: PcWayland, PcTerminal, and d5/d6 name theirs i(=PcTerminal).
def main(argv):
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    wayland, terminal = App(argv[1]), App(argv[2])
    failures = 0
    for ident, what, fn in CHECKS:
        try:
            problems = fn(wayland, terminal) or []
        except OSError as error:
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
