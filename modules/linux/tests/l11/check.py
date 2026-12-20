#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L11: one launcher icon and one task per Linux app, its lifecycle and the shared clipboard.

Reads the two pinned apps that carry it and reports one line per check, "ok <id> <what>"
or "FAIL <id> <what>: <reason>", so a red run can name the check that had to bite.
Nothing here starts a container, a compositor or a device: every check is a fact of the
pinned sources that the contract (contract/interfaces.json) does not cover yet.

  check.py <PcWayland checkout> <Launcher3 checkout>
"""

import re
import sys
from collections.abc import Callable
from pathlib import Path
from xml.parsers import expat

A = "{http://schemas.android.com/apk/res/android}"
CHECKS: list[tuple[str, str, Callable[..., list[str] | None]]] = []


def check(ident, what):
    def register(fn):
        CHECKS.append((ident, what, fn))
        return fn

    return register


def literal(text, name):
    """The value of a Kotlin/Java constant or a string literal assigned to <name>."""
    found = re.search(
        r"\b" + re.escape(name) + r"\s*[:=]\s*(?:String\s*=\s*)?\"([^\"]*)\"", text
    )
    return found.group(1) if found else None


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
SHORTCUT_SYNC = WAYLAND + "/ShortcutSync.kt"
LAUNCH = WAYLAND + "/LaunchActivity.kt"
WINDOW_HUB = WAYLAND + "/WindowHub.kt"
CLIP_SYNC = WAYLAND + "/ClipboardSync.kt"
CLIP_PROVIDER = WAYLAND + "/ClipProvider.kt"
LINUX_APPS = "src/com/android/launcher3/model/LinuxApps.kt"


@check("A1", "PcWayland publishes one dynamic shortcut per Linux launcher entry")
def a1(w, l):
    text, missing = w.need(
        SHORTCUT_SYNC,
        "setDynamicShortcuts(infos)",
        ".setCategories(setOf(CATEGORY_LINUX_APP))",
        ".setIntent(LaunchActivity.intentFor(context, shortcut.id))",
        ".setIcon(catalog.iconFor(shortcut))",
        ".setRank(rank)",
        ".setActivity(ComponentName(context, host))",
    )
    return missing or (
        None
        if 'CATEGORY_LINUX_APP = "org.lineageos.pcwayland.category.LINUX_APP"' in text
        else ["the shortcut category is not the one Launcher3 reads"]
    )


@check("A2", "a Linux app removed from its container loses its launcher entry")
def a2(w, l):
    _, missing = w.need(
        SHORTCUT_SYNC,
        "shortcuts.disableShortcuts(plan.remove.toList())",
        "val plan = ShortcutPlan.of(apps, shortcuts.dynamicShortcuts.map { it.id }.toSet())",
        "if (plan.isSameAs(published) && plan.remove.isEmpty() && !hasChanged) return",
    )
    return missing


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
    # Namespaced names come out as "uri}local"; the checks look them up as "{uri}local".
    parser = expat.ParserCreate(namespace_separator="}")

    def start(tag, attrs):
        node = Node(tag, {("{" + k if "}" in k else k): v for k, v in attrs.items()})
        stack[-1].children.append(node)
        stack.append(node)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _tag: stack.pop()
    parser.Parse(Path(path).read_bytes(), True)
    return root


@check(
    "A3", "the shortcuts are spread over the launcher activities the manifest declares"
)
def a3(w, l):
    _, missing = w.need(
        SHORTCUT_SYNC,
        "plan.byHost(shortcuts.maxShortcutCountPerActivity, hosts.size)",
        "queryIntentActivities(launcher, 0)",
        ".filter { it == APPS_ACTIVITY || it.startsWith(HOLDER_PREFIX) }",
    )
    if missing:
        return missing
    manifest = parse_xml(w.root / "AndroidManifest.xml")
    aliases = [
        alias
        for alias in manifest.iter("activity-alias")
        if alias.get(A + "targetActivity") == ".AppsActivity"
        and re.fullmatch(r"\.LinuxApps\d+", alias.get(A + "name") or "")
    ]
    return (
        None
        if len(aliases) == 39
        else [f"{len(aliases)} LinuxApps aliases, the README counts 39"]
    )


@check("A4", "Launcher3 lists each published shortcut as an app of its own")
def a4(w, l):
    _, missing = l.need(
        LINUX_APPS,
        'const val CATEGORY = "org.lineageos.pcwayland.category.LINUX_APP"',
        ".filter { it.isEnabled && it.categories?.contains(CATEGORY) == true }",
        "val info = LinuxAppInfo(shortcut)",
        "apps.add(info, null, false)",
        "iconCache.getShortcutIcon(info, shortcut)",
        "ComponentName(PACKAGE, CLASS_PREFIX + shortcutId)",
        'private const val CLASS_PREFIX = "linux:"',
    )
    return missing


@check("A5", "PcWayland's own launcher activities are hidden, its Linux apps are not")
def a5(w, l):
    _, missing = l.need(
        "src/com/android/launcher3/AppFilter.java", "!LinuxApps.isHolder(app)"
    )
    if missing:
        return missing
    _, missing = l.need(
        LINUX_APPS,
        "component?.packageName == PACKAGE && !component.className.startsWith(CLASS_PREFIX)",
    )
    return missing


@check("A6", "the app list follows installs, removals and shortcut changes")
def a6(w, l):
    _, missing = l.need(
        "src/com/android/launcher3/model/LoaderTask.java",
        "LinuxApps.reload(mContext, mIconCache, mBgAllAppsList, user)",
    )
    missing += l.need(
        "src/com/android/launcher3/model/ModelLauncherCallbacks.kt",
        "taskExecutor.accept(LinuxAppsChangedTask(user))",
        "if (LinuxApps.PACKAGE in packageNames)",
    )[1]
    return missing


@check(
    "A7",
    "a tap starts the Linux app through its shortcut, never the PcWayland activity",
)
def a7(w, l):
    _, missing = l.need(
        "src/com/android/launcher3/views/ActivityContext.java",
        "String linuxShortcutId = item instanceof LinuxAppInfo linux ? linux.getShortcutId() : null;",
        "boolean isShortcut = linuxShortcutId != null ||",
        ".startShortcut(",
    )
    missing += l.need(
        "quickstep/src/com/android/launcher3/taskbar/TaskbarActivityContext.java",
        "LinuxApps.start(this, linux, getSingleActivityLaunchOptions(info).toBundle())",
    )[1]
    return missing


@check("A8", "the app menu carries its jump list, App info and Uninstall")
def a8(w, l):
    _, missing = l.need(
        "quickstep/src/com/android/launcher3/uioverrides/QuickstepLauncher.java",
        "shortcuts.addAll(0, LinuxApps.<QuickstepLauncher>actionFactories())",
    )
    missing += l.need(
        "quickstep/src/com/android/launcher3/taskbar/TaskbarPopupController.java",
        "shortcuts.addAll(LinuxApps.<BaseTaskbarContext>actionFactories())",
    )[1]
    missing += l.need(
        "src/com/android/launcher3/util/PackageManagerHelper.java",
        "if (LinuxApps.startInfo(context, info, opts)) {",
    )[1]
    missing += l.need(
        "src/com/android/launcher3/SecondaryDropTarget.java",
        "ComponentName linuxApp = LinuxApps.uninstallTargetOf(item);",
        "if (LinuxApps.uninstall(context, cn)) {",
    )[1]
    missing += l.need(
        LINUX_APPS,
        "fun <T : ActivityContext> actionFactories()",
        "fun startInfo(context: Context, item: ItemInfo?, options: Bundle?): Boolean",
        "fun uninstallTargetOf(item: ItemInfo?): ComponentName?",
        "fun uninstall(context: Context, target: ComponentName?): Boolean",
    )[1]
    return missing


@check(
    "A9", "search matches the app's desktop keywords, the App Library its categories"
)
def a9(w, l):
    _, missing = l.need(
        "src/com/android/launcher3/allapps/search/DefaultAppSearchAlgorithm.java",
        "|| LinuxApps.matchesKeywords(info, queryTextLower)",
    )
    missing += l.need(
        LINUX_APPS,
        "fun matchesKeywords(info: AppInfo, queryLower: String): Boolean",
        "fun categoriesOf(info: AppInfo): List<String>",
    )[1]
    missing += l.need(
        "src/com/android/launcher3/allapps/PcAppLibrary.java",
        "List<String> declared = LinuxApps.categoriesOf(app);",
    )[1]
    return missing


@check("A10", "the icon and the name of the shortcut are what All Apps shows")
def a10(w, l):
    _, missing = l.need(
        "src/com/android/launcher3/icons/IconCache.kt",
        "if (application is LinuxAppInfo) {",
        "private fun getLinuxAppIcon(info: LinuxAppInfo, lookupFlag: CacheLookupFlag) =",
        "getShortcutIcon(info, info.shortcut, lookupFlags = lookupFlag)",
    )
    return missing


@check("B1", "both apps agree on every name of the launcher entry")
def b1(w, l):
    launcher, missing = l.need(LINUX_APPS)
    if missing and launcher is None:
        return missing
    published, missing = w.need(SHORTCUT_SYNC)
    names = {
        "category": literal(launcher, "CATEGORY"),
        "package": literal(launcher, "PACKAGE"),
        "keywords": literal(launcher, "EXTRA_KEYWORDS"),
        "categories": literal(launcher, "EXTRA_CATEGORIES"),
        "action ids": literal(launcher, "EXTRA_ACTION_IDS"),
        "action names": literal(launcher, "EXTRA_ACTION_NAMES"),
        "uninstall": literal(launcher, "EXTRA_CAN_UNINSTALL"),
    }
    failures = [
        f"Launcher3 names no {what}" for what, value in names.items() if not value
    ]
    if failures:
        return failures
    pairs = [
        (names["category"], "CATEGORY_LINUX_APP"),
        (names["keywords"], "EXTRA_KEYWORDS"),
        (names["categories"], "EXTRA_CATEGORIES"),
        (names["action ids"], "EXTRA_ACTION_IDS"),
        (names["action names"], "EXTRA_ACTION_NAMES"),
        (names["uninstall"], "EXTRA_CAN_UNINSTALL"),
    ]
    for value, constant in pairs:
        if f'"{value}"' not in published:
            failures.append(f"PcWayland does not write {value} ({constant})")
    for screen in (".LaunchAction", ".LinuxAppInfoActivity", ".UninstallActivity"):
        if screen not in launcher:
            failures.append(f"Launcher3 does not open PcWayland's {screen}")
    manifest = w.read("AndroidManifest.xml")
    for screen in (
        ".LaunchAction",
        ".LinuxAppInfoActivity",
        ".UninstallActivity",
        ".CloseRequestReceiver",
    ):
        if screen not in manifest:
            failures.append(f"PcWayland declares no {screen}")
    # The launch extras are Kotlin templates on Launcher3's side ("$PACKAGE.extra.SHORTCUT"): expand
    # them with the package before comparing them with the strings PcWayland's LaunchActivity writes.
    launch = w.read(LAUNCH) or ""
    for name in ("EXTRA_SHORTCUT", "EXTRA_ACTION"):
        value = (literal(launcher, name) or "").replace("$PACKAGE", names["package"])
        if not value:
            failures.append(f"Launcher3 names no {name}")
        elif f'"{value}"' not in launch:
            failures.append(
                f"PcWayland's LaunchActivity does not read {value} ({name})"
            )
    return failures


@check("B2", "every Linux window names its app in the task identity, both sides agree")
def b2(w, l):
    launcher, missing = l.need(LINUX_APPS)
    hub, missing_hub = w.need(WINDOW_HUB)
    if missing or missing_hub:
        return missing + missing_hub
    theirs = literal(launcher, "TASK_PREFIX")
    ours = literal(hub, "TASK_APP_PREFIX")
    failures = []
    if not theirs or not ours:
        failures.append("one side names no task prefix")
    elif theirs != ours:
        failures.append(f"PcWayland writes {ours}, Launcher3 reads {theirs}")
    failures += [
        f"PcWayland: {n} is missing"
        for n in (
            ".setIdentifier(taskIdentifierOf(record))",
            "private fun taskIdentifierOf(record: Record): String?",
        )
        if n not in hub
    ]
    failures += [
        f"Launcher3: {n} is missing"
        for n in ("private fun linuxAppOf(taskIntent: Intent?): String?",)
        if n not in launcher
    ]
    return failures


@check("B3", "the taskbar shows a Linux app under its own icon and name")
def b3(w, l):
    _, missing = l.need(
        "quickstep/src/com/android/launcher3/taskbar/TaskbarApp.kt",
        "TaskbarApp(LinuxApps.appKeyOf(task.key.baseIntent) ?: task.key.packageName, task.key.userId)",
        "TaskbarApp(LinuxApps.appKeyOf(item) ?: item.targetPackage, item.user.identifier)",
    )
    missing += l.need(
        "quickstep/src/com/android/launcher3/taskbar/TaskbarPopupController.java",
        "AppInfo appInfo = LinuxApps.appKeyOf(key.baseIntent) != null",
    )[1]
    missing += l.need(
        "quickstep/src/com/android/quickstep/TaskIconCache.kt",
        "LinuxApps.labelOf(context, key.baseIntent, UserHandle.of(key.userId))",
    )[1]
    return missing


@check(
    "B4", "a closed window finishes its task, and a user close asks the client first"
)
def b4(w, l):
    _, missing = w.need(
        WINDOW_HUB,
        "override fun onWindowUnmapped(window: Int) {",
        "record.activity?.finishByClient()",
        "fun onCloseRequested(taskId: Int) {",
        "requestClose(window)",
        "NativeCompositor.nativeClose(window)",
        "activity.showNotResponding(onWait = { watchClose(window, record) }, onClose = { forceClose(window) })",
    )
    missing += w.need(
        "AndroidManifest.xml",
        'android:name="org.lineageos.window.PROPERTY_HANDLES_CLOSE_REQUEST"',
        'android:name=".CloseRequestReceiver"',
    )[1]
    if "finishByClient()" not in (w.read(WAYLAND + "/WindowActivity.kt") or ""):
        missing.append("WindowActivity has no finishByClient")
    return missing


@check("C1", "Android's clipboard and the Linux selection are one")
def c1(w, l):
    _, missing = w.need(
        CLIP_SYNC,
        "manager.addPrimaryClipChangedListener(this)",
        "NativeCompositor.clipboardListener = this",
        "NativeCompositor.setClip(ClipKind.Text, it.toString().toByteArray())",
        "NativeCompositor.setClip(ClipKind.Image, it)",
        "NativeCompositor.setClip(ClipKind.Files, FileUris.uriListOf(paths).toByteArray())",
        "override fun onClipboard(kind: ClipKind, data: ByteArray)",
    )
    missing += w.need(
        WAYLAND + "/WaylandApp.kt",
        "clipboard = ClipboardSync(this) { windows.focusedHome() }",
    )[1]
    return missing


@check("C2", "a clip that came from Linux is never sent back to it")
def c2(w, l):
    text, missing = w.need(
        CLIP_SYNC,
        "if (description.extras?.getBoolean(FROM_LINUX) == true) return",
        "putBoolean(FROM_LINUX, true)",
        "if (timestamp != 0L && timestamp == lastTimestamp) return",
    )
    if missing:
        return missing
    if not literal(text, "FROM_LINUX"):
        return ["FROM_LINUX names no extra"]
    return []


@check("C3", "a picture on the clipboard is served read-only, to the reader only")
def c3(w, l):
    text, missing = w.need(
        CLIP_PROVIDER,
        "ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)",
        "override fun insert(uri: Uri, values: ContentValues?): Uri? = null",
        'private val NAME = Regex("clip-\\\\d+\\\\.png")',
    )
    if missing:
        return missing
    authority = literal(text, "AUTHORITY")
    if not authority or authority not in (w.read("AndroidManifest.xml") or ""):
        return [f"ClipProvider's {authority} is not declared in the manifest"]
    manifest = parse_xml(w.root / "AndroidManifest.xml")
    provider = next(
        (p for p in manifest.iter("provider") if p.get(A + "authorities") == authority),
        None,
    )
    if provider is None:
        return [f"no provider for {authority}"]
    failures = []
    if provider.get(A + "exported") != "false":
        failures.append("ClipProvider is exported")
    if provider.get(A + "grantUriPermissions") != "true":
        failures.append(
            "ClipProvider grants no URI permission: the reader could not open the picture"
        )
    requested = {
        element.get(A + "name") for element in manifest.iter("uses-permission")
    }
    for permission in (
        "android.permission.READ_CLIPBOARD_IN_BACKGROUND",
        "android.permission.UNLIMITED_SHORTCUTS_API_CALLS",
    ):
        if permission not in requested:
            failures.append(f"{permission} is not requested")
    return failures


@check("C4", "a picture on the clipboard is bounded")
def c4(w, l):
    _, missing = w.need(
        CLIP_SYNC, "readNBytes(MAX_IMAGE_BYTES + 1)", "bytes.size > MAX_IMAGE_BYTES -"
    )
    return missing


def main(argv):
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    wayland, launcher = App(argv[1]), App(argv[2])
    failures = 0
    for ident, what, fn in CHECKS:
        try:
            problems = fn(wayland, launcher) or []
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
