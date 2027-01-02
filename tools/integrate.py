#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Integrate a module of the contract into a synced LineageOS tree, and check it.

The tree is built by the build system, never by hand: the local manifest of the
module's sources, its patch sets, the product fragment that installs every app
and daemon they declare, the board settings they need and its kernel fragment are
all written here. Every name comes from contract/interfaces.json (the declared
modules and sources) and from the Android.bp files of the sources, none is
written by hand. --module names a declared module (default: linux); --source
still selects sources one by one, for a contract without modules.

  integrate.py apply        <tree> [--module NAME | --source NAME...]
  integrate.py verify       <tree> [--module NAME | --source NAME...]
  integrate.py check-output <product-out> --tree TREE [--module NAME | --source NAME...]
  integrate.py flash        <zip> --serial SERIAL

An asset module (declared with no sources: branding) installs what the options of the apply command give: the boot animation, the recovery pictures and the recovery colours, and nothing else; an option left out of a later apply takes its files back to the upstream state.
apply is idempotent: a patch already applied is left alone, a file already written
is rewritten with the same content. verify reads the tree and reports every
difference, so a build is started only on a tree that matches this repository.
check-output reads a finished build: every module of the sources is at the path
its Android.bp gives it, and the kernel carries the fragment's options. flash
sideloads a ROM zip onto one device and stops; rebooting it is the owner's step.

A module without sources declares [] once: nothing is pinned and no patch set
is applied. Its tree files under modules/<name>/overlay/ are copied to
vendor/extra/<name>/, and its declared options are rendered into
vendor/extra/<module>/options.conf, every value from --option KEY=VALUE, the
value the conf already carries winning over the declared default until the
caller changes it.

Exit status: 0 success, 1 a check failed, 2 the contract, a source or an argument
is unusable.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import apps_module
import kernel_config
import local_manifest
import module_registry as modules
import patchset
import pc_image
import platform_patches
import projects

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract/interfaces.json"
# A contract without modules (older layout, tests) keeps the tree-top folders;
# the module layout is the default otherwise.
_LEGACY_PATCHES = ROOT / "patches"
PATCHES = (
    _LEGACY_PATCHES
    if _LEGACY_PATCHES.is_dir()
    else ROOT / "modules" / modules.DEFAULT / "patches"
)
_LEGACY_FRAGMENT = ROOT / "overlay/kernel/container.config"
FRAGMENT = (
    _LEGACY_FRAGMENT
    if _LEGACY_FRAGMENT.exists()
    else ROOT / "modules" / modules.DEFAULT / "overlay/kernel/container.config"
)
EXTRA = Path("vendor/extra")
BOARD = EXTRA / "BoardConfigExtra.mk"
EMPTY_ASSETS = {
    "bootanimation": None,
    "recovery_images": None,
    "recovery_colors": None,
    "diagnostics": None,
}
# The colours of a recovery are constants of its C++ code (SetColor) and one
# picture sits in one prebuilt_res module per density, so no overlay can
# change either of them: an asset module rewrites the two in the synced tree,
# from the options of the caller, and leaves the recovery at the revision the
# tree gives it.
RECOVERY = Path("bootable/recovery")
RECOVERY_UI = RECOVERY / "recovery_ui/screen_ui.cpp"
GR_COLOR = re.compile(r"gr_color\(([^()]*)\)")
# The definition, not one of the SetColor(UIElement::X) calls that precede it.
SET_COLOR = re.compile(r"::SetColor\(UIElement\s+\w+\)")
CASE_LABEL = re.compile(r"case UIElement::([A-Za-z0-9_]+):")
HEX_COLOR = re.compile(r"^([A-Z][A-Za-z0-9_]*)=(#?[0-9A-Fa-f]{6})$")
CONF_NAME = "options.conf"
OPTION_KEY = re.compile(r"^[a-z][a-z0-9_]*$")


def paths_of(module):
    """The tree paths one module writes: its local manifest, product fragment,
    product inherit line and board block markers."""
    return {
        "manifest": Path(f".repo/local_manifests/{module}.xml"),
        "product": EXTRA / module / "product.mk",
        "inherit": f"$(call inherit-product-if-exists, vendor/extra/{module}/product.mk)",
        "product_begin": (
            f"# >>> {module} (product): written by tools/integrate.py, "
            "re-run it instead of editing this block"
        ),
        "product_end": f"# <<< {module} (product)",
        "begin": (
            f"# >>> {module}: written by tools/integrate.py, "
            "re-run it instead of editing this block"
        ),
        "end": f"# <<< {module}",
    }


# The tree paths of the default module, kept as plain names for callers that read them.
_DEFAULT = paths_of(modules.DEFAULT)
# The local manifest of this repository is one file per module; repo reads every
# *.xml below .repo/local_manifests, so a tree patched by hand earlier must not
# keep another.
MANIFEST = _DEFAULT["manifest"]
PRODUCT = _DEFAULT["product"]
INHERIT = _DEFAULT["inherit"]
# LineageOS inherits vendor/extra/product.mk from vendor/lineage/config/common.mk;
# other AOSP-based ROMs do not, so when no makefile the product build reads includes
# it, the inherit is added to the device product makefile instead.
INHERIT_PRODUCT = "$(call inherit-product-if-exists, vendor/extra/product.mk)"
PRODUCT_INCLUDE = "vendor/extra/product.mk"
PRODUCT_BEGIN = _DEFAULT["product_begin"]
PRODUCT_END = _DEFAULT["product_end"]
LOCAL_DIR_MK = re.compile(r"\$\(LOCAL_DIR\)/([^\s:]+\.mk)")
BEGIN = _DEFAULT["begin"]
END = _DEFAULT["end"]
ROM_ZIP = re.compile(r"^lineage-[^-]+-[0-9]{8}-[A-Za-z]+-[A-Za-z0-9_-]+\.zip$")
# Soong blocks that reach PRODUCT_PACKAGES, with the partition property that
# decides where the build installs them.
BLOCK = re.compile(r"^(\w+) \{\s*$")
PROPERTY = re.compile(r"^ {4}([a-z_]+):\s*(.+?),?\s*$")


class IntegrationError(Exception):
    """The tree, the sources or the arguments cannot be used."""


def soong_modules(text):
    """Every module block of an Android.bp text: {kind, name, props}."""
    modules, current, depth = [], None, 0
    for line in text.splitlines():
        block = BLOCK.match(line)
        if block and depth == 0:
            current, depth = {"kind": block.group(1), "name": "", "props": {}}, 1
            continue
        if current is None:
            continue
        if depth == 1:
            prop = PROPERTY.match(line)
            if prop:
                current["props"][prop.group(1)] = prop.group(2).strip().strip('"')
        depth += line.count("{") - line.count("}")
        if depth == 0:
            current["name"] = current["props"].get("name", "")
            if current["name"]:
                modules.append(current)
            current = None
    return modules


def source_modules(tree, contract, names):
    """{source: [module]} for the sources named, read from every Android.bp of
    the source: a daemon sits next to its own Blueprint file, in a subdirectory.
    Android.bp files below a tests/ directory of the source are test fixtures of
    the upstream project (test apps, the dummy app of a fork): they never take
    part in the build, so they are not read."""
    found = {}
    for name in names:
        path = contract[name]["path"]
        if not path:
            raise IntegrationError(f"{name}: the contract gives it no path in the tree")
        if not contract[name].get("product_modules", True):
            # The product installs nothing from the source: no blueprint is read.
            found[name] = []
            continue
        source_dir = Path(tree) / path
        blueprints = sorted(
            blueprint
            for blueprint in source_dir.rglob("Android.bp")
            if "tests" not in blueprint.parent.relative_to(source_dir).parts
        )
        if not blueprints:
            raise IntegrationError(f"{source_dir}: no Android.bp")
        modules = []
        for bp in blueprints:
            try:
                text = bp.read_text(encoding="utf-8")
            except OSError as error:
                raise IntegrationError(f"{name}: {error}") from error
            for module in soong_modules(text):
                # The contract names the modules a source declares but the product does
                # not install (the Go variants of the Launcher3 fork override the regular
                # launcher: run 51101720757).
                if module["name"] in contract[name].get("exclude_modules", ()):
                    continue
                module["file"] = bp
                modules.append(module)
        if not modules:
            raise IntegrationError(f"{Path(tree) / path}: no module block")
        found[name] = modules
    return found


def installed(modules):
    """The PRODUCT_PACKAGES entry and the installed paths of every app and daemon:
    an android_app, or a cc_binary that declares an init service (init_rc). A binary
    without one, such as a tool of a dependency source, is not part of the product.
    A cc_binary with an init service that is not system_ext is an upstream platform
    daemon (vold, snapuserd): the ROM already builds it from the same source the
    patches change, so a source with only platform daemons needs no product
    fragment, and the module carries its change as patches."""
    packages, paths, candidates = [], [], False
    for module in modules:
        kind, name, props = module["kind"], module["name"], module["props"]
        if kind != "android_app" and not (kind == "cc_binary" and "init_rc" in props):
            continue
        candidates = True
        if props.get("system_ext_specific") != "true":
            if kind == "cc_binary":
                continue
            raise IntegrationError(
                f"{name}: a {kind} of the Linux stack installs into system_ext: "
                "system_ext_specific: true is missing"
            )
        if kind == "android_app":
            if props.get("privileged") != "true":
                raise IntegrationError(
                    f"{name}: a system_ext app of the Linux stack is privileged"
                )
            paths.append(f"system_ext/priv-app/{name}/{name}.apk")
        else:
            paths.append(f"system_ext/bin/{name}")
        packages.append(name)
        init_rc = props.get("init_rc", "")
        for rc in re.findall(r'"?([A-Za-z0-9_.-]+\.rc)"?', init_rc):
            paths.append(f"system_ext/etc/init/{rc}")
    if not candidates:
        raise IntegrationError("the sources declare no app or daemon to install")
    return sorted(set(packages)), paths


def board_value(boards, variable):
    """The words of a make variable across the device board files, continuations joined."""
    words = []
    for board in boards:
        lines = board.read_text(encoding="utf-8").splitlines()
        index = 0
        while index < len(lines):
            match = re.match(rf"^{variable}\s*:?=\s*(.*)$", lines[index])
            index += 1
            if match is None:
                continue
            text = match.group(1)
            while text.rstrip().endswith("\\") and index < len(lines):
                text = text.rstrip()[:-1] + " " + lines[index]
                index += 1
            words.extend(text.split())
    return words


def kernel_configs(tree, contract):
    """(kernel source, configs directory) of the device's board files, never from here.
    A kernel tree carries arch/*/configs for every architecture it knows; the one that
    is built is the directory holding every file TARGET_KERNEL_CONFIG names."""
    boards = sorted(Path(tree).glob("device/*/*/BoardConfig*.mk"))
    sources = set(board_value(boards, "TARGET_KERNEL_SOURCE"))
    if len(sources) != 1:
        raise IntegrationError(
            f"device/*/*/BoardConfig*.mk: {len(sources)} kernel sources, one expected"
        )
    source = sources.pop()
    configs = sorted((Path(tree) / source).glob("arch/*/configs"))
    names = board_value(boards, "TARGET_KERNEL_CONFIG")
    if names:
        configs = [d for d in configs if all((d / name).is_file() for name in names)]
    if len(configs) != 1:
        raise IntegrationError(
            f"{source}: {len(configs)} arch/*/configs directories, one expected"
        )
    return source, configs[0]


def daemon_sepolicy(tree, contract, names, modules):
    """The system_ext private policy directory next to the daemon's Android.bp."""
    dirs = []
    for name in names:
        for module in modules[name]:
            if module["kind"] != "cc_binary" or "init_rc" not in module["props"]:
                continue
            policy = module["file"].parent / "sepolicy/private"
            if not policy.is_dir():
                raise IntegrationError(f"{module['name']}: {policy} is missing")
            dirs.append(policy.relative_to(tree).as_posix())
    if len(dirs) != 1:
        raise IntegrationError(
            f"{len(dirs)} sepolicy/private directories for the daemons, one expected"
        )
    return dirs[0]


def manifest_text(contract, names):
    """The local manifest of the chosen sources, rendered by the same rules."""
    text = local_manifest.render({name: contract[name] for name in names})
    return text.replace(
        "Generated by tools/local_manifest.py from the contract; do not edit.",
        "Generated by tools/integrate.py from the contract: the sources of the Linux build; do not edit.",
    )


def product_text(packages):
    lines = [
        "# Generated by tools/integrate.py from the Android.bp files of the sources.",
        "# Do not edit: add a module to its source and re-run apply.",
        "PRODUCT_PACKAGES += \\",
    ]
    lines += [f"    {name} \\" for name in packages]
    lines[-1] = lines[-1].rstrip(" \\")
    return "\n".join(lines) + "\n"


def board_block(lines, module=modules.DEFAULT):
    paths = paths_of(module)
    return "\n".join([paths["begin"], *lines, paths["end"]]) + "\n"


def board_text(current, lines, module=modules.DEFAULT):
    """The board file with the module's block replaced, its other lines kept."""
    paths = paths_of(module)
    begin, end = paths["begin"], paths["end"]
    if begin in current:
        head, rest = current.split(begin, 1)
        tail = rest.split(end, 1)[1] if end in rest else ""
        body = head + board_block(lines, module) + tail.lstrip("\n")
    else:
        if current:
            body = (
                current
                + ("" if current.endswith("\n") else "\n")
                + "\n"
                + board_block(lines, module)
            )
        else:
            body = board_block(lines, module)
    for line in lines:
        if body.count(line) > 1:
            raise IntegrationError(
                f"{BOARD}: {line!r} is already in the file outside the block: remove it"
            )
    return body


def makefile_includes(path):
    """True when an active (uncommented) makefile line includes vendor/extra/product.mk."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(
        PRODUCT_INCLUDE in line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def device_product_makefiles(tree, device=None):
    """The existing product makefiles listed by device/*/*/AndroidProducts.mk.

    The tree's device is the directory carrying AndroidProducts.mk; when several
    do, device (the caller's device input) picks the one it names, and the
    selection is refused otherwise.
    """
    tree = Path(tree)
    devices = {
        apmk.parent.name: apmk.parent
        for apmk in sorted(tree.glob("device/*/*/AndroidProducts.mk"))
    }
    if device and device in devices:
        devices = {device: devices[device]}
    if len(devices) > 1:
        raise IntegrationError(
            f"{tree}: several devices carry an AndroidProducts.mk "
            f"({', '.join(sorted(devices))}): pass --device or add "
            f"'{INHERIT_PRODUCT}' to the device product makefile manually"
        )
    listed = []
    for folder in devices.values():
        for line in (
            (folder / "AndroidProducts.mk")
            .read_text(encoding="utf-8", errors="replace")
            .splitlines()
        ):
            if line.lstrip().startswith("#"):
                continue
            for name in LOCAL_DIR_MK.findall(line):
                if name.startswith("/") or ".." in Path(name).parts:
                    continue
                target = folder / name
                if target.is_file() and target not in listed:
                    listed.append(target)
    return sorted(listed)


def product_inherit_state(tree, device=None):
    """(included, product makefiles): whether a makefile the product build reads
    already includes vendor/extra/product.mk, and the device product makefiles
    that carry or must receive the inherit."""
    tree = Path(tree)
    configs = [
        path
        for config in sorted(tree.glob("vendor/*/config"))
        for path in sorted(config.rglob("*.mk"))
    ]
    if any(makefile_includes(path) for path in configs):
        return True, []
    makefiles = device_product_makefiles(tree, device)
    if any(makefile_includes(path) for path in makefiles):
        return True, makefiles
    if not makefiles:
        raise IntegrationError(
            f"no device product makefile found in {tree} "
            f"(device/*/*/AndroidProducts.mk) and no vendor/*/config makefile "
            f"includes {PRODUCT_INCLUDE}: add '{INHERIT_PRODUCT}' to your device "
            "product makefile manually"
        )
    return False, makefiles


def product_inherit_text(current, module=modules.DEFAULT):
    """The product makefile with this repository's inherit block at its end."""
    paths = paths_of(module)
    begin, end = paths["product_begin"], paths["product_end"]
    block = f"{begin}\n{INHERIT_PRODUCT}\n{end}\n"
    if begin in current:
        head, rest = current.split(begin, 1)
        tail = rest.split(end, 1)[1] if end in rest else ""
        return head + block + tail.lstrip("\n")
    if not current:
        return block
    return current + ("" if current.endswith("\n") else "\n") + "\n" + block


def overlay_files(tree, selection):
    """The module's sepolicy: every file under modules/<name>/overlay/sepolicy/ is
    installed as vendor/extra/<name>/sepolicy/... and the directory is exported to
    the build with one SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS line. The kernel fragment
    and the board file are placed by the other wiring; a module without its own
    sepolicy writes nothing."""
    directory = selection.directory
    if directory is None or not (directory / "overlay" / "sepolicy").is_dir():
        return []
    module = directory / "overlay" / "sepolicy"
    target = tree / EXTRA / selection.module / "sepolicy"
    vendor = None
    for path in sorted(module.iterdir()):
        if path.is_dir():
            if path.name == "vendor":
                vendor = path
                continue
            raise IntegrationError(
                f"{path}: a sepolicy subdirectory is not installed: put the policy "
                "files in overlay/sepolicy/ (vendor/ is the one exception)"
            )
        ensure(
            target / path.relative_to(module),
            path.read_text(encoding="utf-8"),
        )
    lines = []
    if any(path.is_file() for path in module.iterdir()):
        lines = [
            f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {EXTRA}/{selection.module}/sepolicy"
        ]
    if vendor:
        # A module may also carry vendor policy, the shape the platform itself
        # gives the USB gadget HAL (the one domain allowed to configure the
        # gadget in configfs): files under overlay/sepolicy/vendor/, the
        # directory exported with one BOARD_VENDOR_SEPOLICY_DIRS line.
        for source in sorted(vendor.rglob("*")):
            if source.is_file():
                ensure(
                    tree
                    / EXTRA
                    / selection.module
                    / "sepolicy"
                    / "vendor"
                    / source.relative_to(vendor),
                    source.read_text(encoding="utf-8"),
                )
        lines.append(
            f"BOARD_VENDOR_SEPOLICY_DIRS += {EXTRA}/{selection.module}/sepolicy/vendor"
        )
    return lines


def ensure(path, text):
    """Write text when the file differs; return True when it was written."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def copy_same(target, source):
    """Copy the file when the target differs from it, like ensure()."""
    try:
        if target.read_bytes() == source.read_bytes():
            return False
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return True


def validate_bootanimation(path):
    """A readable zip with a desc.txt, refused loudly otherwise."""
    path = Path(path)
    if not path.is_file():
        raise IntegrationError(f"{path}: no boot animation file")
    try:
        with zipfile.ZipFile(path) as archive:
            if "desc.txt" not in archive.namelist():
                raise zipfile.BadZipFile("no desc.txt")
    except (OSError, zipfile.BadZipFile) as error:
        raise IntegrationError(f"{path}: not a boot animation: {error}") from error


def parse_colors(text):
    """{element: (red, green, blue)} of NAME=RRGGBB pairs, refused loudly otherwise."""
    colors = {}
    for item in text.replace(",", " ").split():
        match = HEX_COLOR.match(item)
        if match is None:
            raise IntegrationError(
                f"recovery colors: {item!r} is not NAME=RRGGBB "
                "(a UIElement case of the recovery switch and a six-digit colour)"
            )
        name, value = match.groups()
        value = value.removeprefix("#")
        colors[name] = tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))
    if not colors:
        raise IntegrationError("recovery colors: no NAME=RRGGBB pair")
    return colors


def color_groups(text):
    """The (labels, body) groups of the UIElement switch of the file text.

    A group is the run of consecutive case UIElement::LABEL: lines and the
    statements up to the break that ends it; several labels share one body and
    the unlabelled default case belongs to no group. The colours are constants
    of the recovery C++ code, so only this switch is read: from the line carrying
    SetColor(UIElement definition on, to the next line holding a brace of its own.
    """
    lines = text.splitlines(keepends=True)
    start = next(
        (index for index, line in enumerate(lines) if SET_COLOR.search(line)),
        None,
    )
    if start is None:
        raise IntegrationError(
            f"{RECOVERY_UI}: no SetColor(UIElement ...): the recovery moved, "
            "update the module"
        )
    groups, labels, body = [], [], None
    for index in range(start, len(lines)):
        line = lines[index]
        if line.startswith("}"):
            break
        label = CASE_LABEL.match(line.strip())
        if label is not None:
            labels.append(label.group(1))
            continue
        if labels:
            if body is None:
                body = []
            body.append((index, line))
            if line.strip() == "break;":
                groups.append((labels, body))
                labels, body = [], None
    if labels:
        raise IntegrationError(
            f"{RECOVERY_UI}: the case {', '.join(labels)} has no break;"
        )
    return groups


def rewrite_colors(text, colors):
    """The text with the last gr_color of every requested case rewritten.

    A requested label rewrites the colour outside the fastbootd branch of its
    case: the last gr_color(...) of the case body (a fastbootd branch comes
    first, and the plain cases carry a single colour). The alpha of the
    original tuple is kept when it is a plain number, 255 otherwise.
    """
    groups = color_groups(text)
    every = sorted({label for labels, _ in groups for label in labels})
    missing = [name for name in colors if name not in every]
    if missing:
        raise IntegrationError(
            f"{RECOVERY_UI}: no case for {', '.join(missing)}"
            f" (cases: {', '.join(every)})"
        )
    lines = text.splitlines(keepends=True)
    for labels, body in groups:
        wanted = next((colors[label] for label in labels if label in colors), None)
        if wanted is None:
            continue
        index = next((at for at, line in reversed(body) if GR_COLOR.search(line)), None)
        if index is None:
            raise IntegrationError(
                f"{RECOVERY_UI}: no gr_color( in the case {', '.join(labels)}: "
                "the recovery moved, update the module"
            )
        line = lines[index]
        match = GR_COLOR.search(line)
        args = [argument.strip() for argument in match.group(1).split(",")]
        alpha = args[-1] if args[-1].isdigit() else "255"
        inside = f"0x{wanted[0]:02x}, 0x{wanted[1]:02x}, 0x{wanted[2]:02x}, {alpha}"
        lines[index] = (
            line[: match.start()] + f"gr_color({inside})" + line[match.end() :]
        )
    return "".join(lines)


def case_color(text, label):
    """The (red, green, blue) of the last gr_color of the named case, or None.

    None says the case holds no plain colour (an expression, like the dimmed
    tuples of an untouched recovery): verify reports the case as unread, and an
    unknown label refuses loudly.
    """
    body = next((body for labels, body in color_groups(text) if label in labels), None)
    if body is None:
        raise IntegrationError(
            f"{RECOVERY_UI}: no case for {label}: the recovery moved, update the module"
        )
    for _, line in reversed(body):
        match = GR_COLOR.search(line)
        if match is None:
            continue
        args = [argument.strip() for argument in match.group(1).split(",")]
        try:
            return tuple(int(argument, 0) for argument in args[:3])
        except ValueError:
            return None
    raise IntegrationError(f"{RECOVERY_UI}: no gr_color( in the case {label}")


def reset_recovery(tree):
    """The upstream files of the recovery the module owns, back before any write."""
    recovery = tree / RECOVERY
    known = [
        path for path in ("recovery_ui/screen_ui.cpp",) if (recovery / path).exists()
    ]
    if any(recovery.glob("res-*")):
        known.append("res-*")
    if not known:
        return
    code, _, err = patchset.git("checkout", "-q", "--", *known, cwd=str(recovery))
    if code != 0:
        raise IntegrationError(
            f"git checkout in {recovery}: {err.strip() or 'unknown'}"
        )


def pictures_of(images):
    """The caller res-<density>/<picture>.png files, refused when the directory has none."""
    art = Path(images)
    if not art.is_dir():
        raise IntegrationError(f"{art}: no recovery picture directory")
    ours = sorted(art.glob("res-*/*.png"))
    if not ours:
        raise IntegrationError(f"{art}: no recovery picture")
    return ours


def asset_install(tree, selection, options):
    """What the given options of an asset module make of the tree, nothing else.

    A given option is installed: the boot animation is copied and carried by
    the board block (TARGET_BOOTANIMATION), the pictures replace the upstream
    ones, the colours are rewritten. An option left out takes that part back
    off: the upstream file is restored, the board line goes, so re-running
    apply after dropping an option leaves the tree consistent with the options.
    """
    tree = Path(tree)
    module = selection.module
    lines = []
    if options.get("diagnostics") is not None:
        diagnostics_install(tree, module, diagnostics_sets(options["diagnostics"]))
    else:
        diagnostics_restore(tree, module)
    target = tree / EXTRA / module / "bootanimation.zip"
    if options["bootanimation"]:
        validate_bootanimation(options["bootanimation"])
        lines.append(f"TARGET_BOOTANIMATION := {EXTRA / module / 'bootanimation.zip'}")
        copy_same(target, options["bootanimation"])
    elif target.exists():
        target.unlink()
    ensure(
        tree / BOARD,
        board_text(
            (tree / BOARD).read_text(encoding="utf-8")
            if (tree / BOARD).exists()
            else "",
            lines,
            module,
        ),
    )
    if not (tree / RECOVERY / ".git").exists():
        if options["recovery_images"] is not None or options["recovery_colors"]:
            raise IntegrationError(
                f"{tree / RECOVERY}: is missing from the tree: the sync did not complete"
            )
        return [], []
    reset_recovery(tree)
    if options["recovery_colors"]:
        path = tree / RECOVERY_UI
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            raise IntegrationError(f"{RECOVERY_UI}: {error}") from error
        rewritten = rewrite_colors(text, options["recovery_colors"])
        if rewritten != text:
            path.write_text(rewritten, encoding="utf-8")
    if options["recovery_images"] is not None:
        for picture in pictures_of(options["recovery_images"]):
            target = tree / RECOVERY / picture.parent.name / "images" / picture.name
            if not target.is_file():
                raise IntegrationError(f"the recovery no longer has {target}")
            copy_same(target, picture)
    return [], []


def leftovers(tree, pathspec, what):
    """The changes the recovery carries on the paths of the module, nothing given."""
    code, out, _ = patchset.git(
        "status",
        "--porcelain",
        "--",
        pathspec,
        cwd=str(tree / RECOVERY),
    )
    if code != 0:
        return [f"{tree / RECOVERY}: cannot read the tree status"]
    return [
        f"{tree / RECOVERY}: carries a {what} change with none given: {line}"
        for line in out.splitlines()
        if line.strip()
    ]


def asset_verify(tree, selection, options):
    """Every difference between the tree and the given options, in reading order."""
    tree = Path(tree)
    module = selection.module
    paths = paths_of(module)
    problems = []
    try:
        board = (tree / BOARD).read_text(encoding="utf-8")
    except OSError:
        board = ""
        problems.append(f"{BOARD}: missing")
    line = f"TARGET_BOOTANIMATION := {EXTRA / module / 'bootanimation.zip'}"
    target = tree / EXTRA / module / "bootanimation.zip"
    if paths["begin"] not in board:
        problems.append(f"{BOARD}: this repository's block is missing")
    if options["bootanimation"]:
        if line not in board:
            problems.append(f"{BOARD}: does not set {line}")
        try:
            want = options["bootanimation"].read_bytes()
            if target.read_bytes() != want:
                problems.append(f"{target}: does not carry the given boot animation")
        except OSError as error:
            problems.append(f"{target}: {error}")
    else:
        if paths["begin"] in board and line in board:
            problems.append(f"{BOARD}: still sets {line} with no boot animation given")
        if target.exists():
            problems.append(
                f"{target}: is still in the tree with no boot animation given"
            )
    if options.get("diagnostics") is not None:
        problems += diagnostics_verify(
            tree, module, diagnostics_sets(options["diagnostics"])
        )
    else:
        state = diagnostics_state(tree, module)
        if state.is_file():
            problems.append(
                f"{state.relative_to(tree)}: diagnostics patches of a previous run"
                " are still recorded: re-run apply without the option to take them off"
            )
    if not (tree / RECOVERY / ".git").exists():
        if options["recovery_colors"] or options["recovery_images"] is not None:
            problems.append(f"{tree / RECOVERY}: is missing from the tree")
        return problems
    if options["recovery_colors"]:
        path = tree / RECOVERY_UI
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            problems.append(str(error))
            text = None
        if text is not None:
            for name, wanted in options["recovery_colors"].items():
                try:
                    current = case_color(text, name)
                except IntegrationError as error:
                    problems.append(str(error))
                    continue
                if current is None:
                    problems.append(
                        f"{RECOVERY_UI}: {name} holds no plain colour "
                        "(the recovery moved, update the module)"
                    )
                elif current != wanted:
                    problems.append(
                        f"{RECOVERY_UI}: {name} is {current}, not the colour given"
                    )
    else:
        problems += leftovers(tree, "recovery_ui/screen_ui.cpp", "colour")
    if options["recovery_images"] is not None:
        ours = []
        try:
            ours = pictures_of(options["recovery_images"])
        except IntegrationError as error:
            problems.append(str(error))
        for picture in ours:
            to = tree / RECOVERY / picture.parent.name / "images" / picture.name
            try:
                if to.read_bytes() != picture.read_bytes():
                    problems.append(f"{to}: does not carry the given picture")
            except OSError as error:
                problems.append(f"{to}: {error}")
    else:
        problems += leftovers(tree, "res-*", "picture")
    return problems


def patch_files(patch):
    """The files a patch changes, read from its own headers."""
    names = set()
    for line in patch.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(("--- ", "+++ ")) and line[4:].split("\t")[0] != "/dev/null":
            name = line[4:].split("\t")[0]
            names.add(name[2:] if name[:2] in ("a/", "b/") else name)
    return names


class Selection:
    """One command's sources, patch directories, module and kernel fragment,
    the module's own directory (None for a module without patch sets), the
    declared module (None for a contract without modules) and the caller's
    --option values."""

    apps = ""

    def __init__(
        self,
        module,
        names,
        patches,
        fragment,
        directory=None,
        declared=None,
        options=None,
    ):
        self.module = module
        self.names = names
        self.patches = patches
        self.fragment = fragment
        self.directory = directory
        self.declared = declared
        self.options = options if options is not None else {}


def select(contract_path, module_name, sources, patches_arg):
    """The selection of a command: a declared module, or explicit sources."""
    declared = modules.load(contract_path)
    if module_name and sources:
        raise IntegrationError("name one --module or the --source list, not both")
    if not module_name and not sources:
        module_name = modules.DEFAULT
    if module_name:
        if not declared:
            raise IntegrationError(f"{contract_path}: the contract declares no modules")
        module = modules.get(declared, module_name)
        patches = (
            [Path(patches_arg)]
            if patches_arg
            else [module["patches"]]
            if "patches" in module
            else []
        )
        return Selection(
            module_name,
            list(module["sources"]),
            patches,
            modules.kernel_fragment(module),
            module["patches"].parent
            if "patches" in module
            else (module["files"][0].parent if module.get("files") else None),
            module,
        )
    if not declared:
        patches = [Path(patches_arg)] if patches_arg else [PATCHES]
        return Selection(modules.DEFAULT, list(sources), patches, FRAGMENT)
    owners = [m for m in declared.values() if any(s in m["sources"] for s in sources)]
    if len(owners) > 1:
        names = ", ".join(sorted(m["name"] for m in owners))
        raise IntegrationError(
            f"the selected sources span several modules ({names}): use --module"
        )
    if not owners:
        patches = [Path(patches_arg)] if patches_arg else []
        return Selection(modules.DEFAULT, list(sources), patches, None)
    owner = owners[0]
    if not all(s in owner["sources"] for s in sources):
        raise IntegrationError(
            f"the selected sources are not all sources of module {owner['name']}: "
            "use --module or list only its sources"
        )
    patches = [Path(patches_arg)] if patches_arg else [owner["patches"]]
    return Selection(
        owner["name"], list(sources), patches, modules.kernel_fragment(owner)
    )


def apply_patches(tree, contract, patch_dirs, names):
    """Apply the sets of the named sources; a set already applied is left alone."""
    sets, problems = patchset.load_dirs(contract, patch_dirs)
    if problems:
        raise IntegrationError("; ".join(problems))
    for name in names:
        if name not in sets:
            continue
        dest = patchset.tree_checkout(
            Path(tree) / contract[name]["path"], name, contract[name], False
        )
        files = sets[name]
        state, applied = patchset.set_state(dest, files)
        if state == "applied":
            continue
        if state != "off":
            raise IntegrationError(
                f"{name}: {applied} of {len(files)} patches applied in {dest}: restore first"
            )
        patchset.require_clean(dest, "apply", files)
        patchset.apply_set(dest, files, name)


def parse_option_arguments(pairs):
    """{key: value} of the --option arguments: KEY=VALUE, keys unique."""
    options = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not OPTION_KEY.match(key) or not value or value != value.strip():
            raise IntegrationError(f"--option {pair!r}: use KEY=VALUE")
        if key in options:
            raise IntegrationError(f"--option {pair!r}: {key} is given twice")
        options[key] = value
    return options


def options_text(module, values):
    """The options.conf content: every declared option, its description as a
    comment and its value."""
    lines = [
        (
            "# Generated by tools/integrate.py from the options of module"
            f" {module['name']}; re-run apply, never edit this file."
        ),
    ]
    for key, option in module["options"].items():
        lines.append(f"# {key}: {option['description']}")
        lines.append(f"{key}={values[key]}")
    return "\n".join(lines) + "\n"


def conf_values(module, conf):
    """{key: value} of an options.conf, refused when a key is unknown to the
    module or carries no '='; an empty value is legal: the caller sets no
    value, the module applies nothing for it."""
    values = {}
    for line in conf.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise IntegrationError(f"{conf}: {line}: the option carries no value")
        if key not in module["options"]:
            raise IntegrationError(
                f"{conf}: no option named {key}"
                f" (options: {', '.join(module['options'])})"
            )
        values[key] = value
    return values


def options_values(tree, module, overrides):
    """{key: value} for options.conf: the caller's --option value, the value
    the tree conf already carries (it wins: a re-run keeps it), else the
    declared default."""
    conf = tree / EXTRA / module["name"] / CONF_NAME
    existing = conf_values(module, conf) if conf.is_file() else {}
    values = {}
    for key, option in module["options"].items():
        if key in overrides:
            values[key] = overrides[key]
        elif key in existing:
            values[key] = existing[key]
        else:
            values[key] = option["default"]
    return values


def generator(selection):
    """The generator of the selected module, or None."""
    return (selection.declared or {}).get("generator")


def target_abi(tree, option):
    """The ABI of the {abi} asset placeholder: the caller's option, else the
    TARGET_CPU_ABI the build itself exported (the one answer a whole checkout
    supports), else the one such value of the device board files, else the ABI
    the build derives from the one TARGET_ARCH of those files ("" when the
    board files say neither)."""
    if option != "auto":
        return option
    answer = os.environ.get("TARGET_CPU_ABI", "")
    if answer:
        return answer
    boards = sorted(Path(tree).glob("device/*/*/BoardConfig*.mk"))
    found = set(board_value(boards, "TARGET_CPU_ABI"))
    if len(found) == 1:
        return found.pop()
    derived = {"arm64": "arm64-v8a", "arm": "armeabi-v7a"}
    arches = set(board_value(boards, "TARGET_ARCH"))
    if len(arches) == 1:
        abi = derived.get(arches.pop())
        if abi:
            return abi
    return ""


def asset_wired(module):
    """True when the module's own overlay copy, options or generator make its files."""
    return bool(module) and bool(
        module.get("overlay") or module.get("options") or module.get("generator")
    )


def is_asset_module(module):
    """True for a module with nothing of its own: the caller's asset options
    (boot animation, recovery pictures, recovery colours) make its files."""
    return bool(module) and module["sources"] == [] and not asset_wired(module)


def asset_arguments(args, selection):
    """{name: Path or dict or None} of the caller's asset options, refused on a
    module whose files its own wiring or sources make."""
    assets = {
        "bootanimation": Path(args.bootanimation) if args.bootanimation else None,
        "recovery_images": (
            Path(args.recovery_images) if args.recovery_images else None
        ),
        "recovery_colors": (
            parse_colors(args.recovery_colors) if args.recovery_colors else None
        ),
        "diagnostics": Path(args.diagnostics) if args.diagnostics else None,
    }
    if any(value is not None for value in assets.values()) and not is_asset_module(
        selection.declared
    ):
        raise IntegrationError(
            f"module {selection.module} takes no caller asset options"
        )
    return assets


def diagnostics_sets(diagnostics):
    """[(repository path, [patch files])] of the caller's diagnostics option:
    the .patch files of the directory are placed one subdirectory per
    tree-relative repository path, at any depth the repository path needs."""
    root = Path(diagnostics)
    if not root.is_dir():
        raise IntegrationError(f"{root}: no diagnostics patch directory")
    sets = {}
    for patch in sorted(root.rglob("*.patch")):
        repository = patch.parent.relative_to(root).as_posix()
        if repository == ".":
            raise IntegrationError(
                f"{patch}: a .patch file sits at the top of the diagnostics "
                "directory: one subdirectory per tree-relative repository path"
            )
        sets.setdefault(repository, []).append(patch)
    if not sets:
        raise IntegrationError(f"{root}: no .patch file in the diagnostics directory")
    return sorted(sets.items())


def diagnostics_state(tree, module):
    """The state file recording the diagnostics patches the tree still carries."""
    return tree / EXTRA / module / "diagnostics.state"


def diagnostics_restore(tree, module):
    """The diagnostics patches of a previous apply taken back off: their files
    checked out again, the state file gone."""
    state = diagnostics_state(tree, module)
    if not state.is_file():
        return
    for line in state.read_text(encoding="utf-8").splitlines():
        repository, _, name = line.partition("\t")
        if not name:
            continue
        dest = tree / repository
        if (dest / ".git").is_dir():
            patchset.git_ok("checkout", "--", name, cwd=str(dest))
    state.unlink()


def diagnostics_install(tree, module, sets):
    """The caller's diagnostics patches applied to the repositories they name,
    and recorded. A patch that no longer applies stops the apply."""
    diagnostics_restore(tree, module)
    record, seen = [], set()
    for repository, patches in sets:
        dest = tree / repository
        if not (dest / ".git").is_dir():
            raise IntegrationError(
                f"{dest}: the diagnostics repository {repository} is missing from "
                "the tree: the sync did not complete"
            )
        for patch in patches:
            code, _, err = patchset.git("apply", str(patch), cwd=str(dest))
            if code != 0:
                raise IntegrationError(
                    f"{repository}: {patch.name} no longer applies: update the "
                    f"caller's diagnostics patches ({err.strip()})"
                )
            for name in sorted(patch_files(patch)):
                if (repository, name) in seen:
                    continue
                seen.add((repository, name))
                record.append(f"{repository}\t{name}")
    state = diagnostics_state(tree, module)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        ("\n".join(sorted(record)) + "\n") if record else "", encoding="utf-8"
    )


def diagnostics_verify(tree, module, sets):
    """Every difference between the tree and the caller's diagnostics patches."""
    problems = []
    for repository, patches in sets:
        dest = tree / repository
        if not (dest / ".git").is_dir():
            problems.append(
                f"{dest}: the diagnostics repository {repository} is missing from the tree"
            )
            continue
        files = set()
        for patch in patches:
            files.update(patch_files(patch))
        _, out, _ = patchset.git(
            "status", "--porcelain", "--", *sorted(files), cwd=str(dest)
        )
        changed = {line[3:] for line in out.splitlines() if line.strip()}
        for name in sorted(files - changed):
            problems.append(
                f"{repository}: {name} carries no diagnostics patch: re-run apply"
            )
        _, out, _ = patchset.git("diff", "--name-only", cwd=str(dest))
        for name in out.splitlines():
            if name and name not in files:
                problems.append(
                    f"{repository}: {name} carries a change the diagnostics patches"
                    " do not make"
                )
    return problems


def install(tree, contract, selection, device=None):
    tree = Path(tree)
    names = selection.names
    if not (tree / ".repo").is_dir():
        raise IntegrationError(f"{tree}: not a synced tree (no .repo)")
    packages = []
    found = None
    if not names and not asset_wired(selection.declared):
        return asset_install(
            tree, selection, getattr(selection, "assets", None) or EMPTY_ASSETS
        )
    paths = paths_of(selection.module)
    if names:
        found = source_modules(tree, contract, names)
        apply_patches(tree, contract, selection.patches, names)
        # The packages are read after the patches: a module a patch adds (a
        # second app of the source) is part of the patched tree that verify
        # reads, so it must reach the product file too.
        found = source_modules(tree, contract, names)
        modules_of = [m for name in names for m in found[name]]
        # A source the product installs nothing from (product_modules: false)
        # contributes no package: the module carries its change as patches.
        packages, _ = installed(modules_of) if modules_of else ([], [])
        # A module without a platform-patches directory (the synthetic test
        # fixtures, the other modules) runs nothing: the tool itself refuses
        # an unknown module name on purpose.
        if (ROOT / "modules" / selection.module / "platform-patches").is_dir():
            platform_patches.apply_tree(ROOT, str(tree), [selection.module])
        ensure(tree / paths["manifest"], manifest_text(contract, names))
    wired = []
    if packages:
        ensure(tree / paths["product"], product_text(packages))
    if packages or not names:
        inherit = tree / EXTRA / "product.mk"
        current = inherit.read_text(encoding="utf-8") if inherit.exists() else ""
        if paths["inherit"] not in current:
            ensure(
                inherit,
                current
                + ("" if not current or current.endswith("\n") else "\n")
                + paths["inherit"]
                + "\n",
            )
        included, product_makefiles = product_inherit_state(tree, device)
        if not included:
            for path in product_makefiles:
                ensure(
                    path,
                    product_inherit_text(
                        path.read_text(encoding="utf-8"), selection.module
                    ),
                )
                wired.append(path.relative_to(tree).as_posix())
    lines = []
    if selection.fragment is not None and selection.fragment.exists():
        _, configs = kernel_configs(tree, contract)
        directory = configs.relative_to(tree).as_posix()
        name = selection.fragment.name
        ensure(tree / directory / name, selection.fragment.read_text(encoding="utf-8"))
        lines.append(f"TARGET_KERNEL_CONFIG += {name}")
        lines.append(f"# {name} is copied to {directory} before the build.")
    daemons = [
        m
        for name in names
        for m in found[name]
        if m["kind"] == "cc_binary"
        and "init_rc" in m["props"]
        and m["props"].get("system_ext_specific") == "true"
    ]
    if daemons:
        lines.append(
            f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {daemon_sepolicy(tree, contract, names, found)}"
        )
    lines.extend(overlay_files(tree, selection))
    board = tree / BOARD
    ensure(
        board,
        board_text(
            board.read_text(encoding="utf-8") if board.exists() else "",
            lines,
            selection.module,
        ),
    )
    module = selection.declared
    if module is not None:
        for source, relative in module.get("overlay", []):
            ensure(
                tree / EXTRA / selection.module / relative,
                source.read_text(encoding="utf-8"),
            )
        values = {}
        if module.get("options"):
            values = options_values(tree, module, selection.options)
            ensure(
                tree / EXTRA / module["name"] / CONF_NAME, options_text(module, values)
            )
        if generator(selection) == "pc-image":
            pc_image.install(tree, str(ROOT), selection.module)
        elif generator(selection):
            abi = target_abi(tree, values["abi"]) or apps_module.recorded_abi(
                tree / EXTRA / module["name"]
            )
            packages = apps_module.apply(
                tree / EXTRA / module["name"],
                selection.apps,
                abi,
            )
    return packages, wired


def verify_overlay_sepolicy(tree, selection, board, problems):
    """What overlay_files installs, and nothing it does not: the private line
    only for a module with flat policy files, the vendor line and copies only
    for a module with a vendor/ directory."""
    if selection.directory is None:
        return
    module_sep = selection.directory / "overlay" / "sepolicy"
    if not module_sep.is_dir():
        return
    copy_dir = tree / EXTRA / selection.module / "sepolicy"
    flat, vendor = [], None
    for path in sorted(module_sep.iterdir()):
        if not path.is_dir():
            flat.append(path)
        elif path.name == "vendor":
            vendor = path
        else:
            problems.append(
                f"{path.name}: a sepolicy subdirectory of module "
                f"{selection.module} is not installed"
            )
    sources = list(flat)
    lines = []
    if flat:
        lines.append(
            f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {EXTRA}/{selection.module}/sepolicy"
        )
    if vendor:
        sources += [p for p in sorted(vendor.rglob("*")) if p.is_file()]
        lines.append(
            f"BOARD_VENDOR_SEPOLICY_DIRS += {EXTRA}/{selection.module}/sepolicy/vendor"
        )
    for path in sources:
        copy = copy_dir / path.relative_to(module_sep)
        try:
            if copy.read_text(encoding="utf-8") != path.read_text(encoding="utf-8"):
                problems.append(
                    f"{copy.relative_to(tree)}: not the sepolicy file of this module"
                )
        except OSError:
            problems.append(f"{copy.relative_to(tree)}: missing")
    for line in lines:
        if line not in board:
            problems.append(f"{BOARD}: does not export {line.split(' += ')[1]}")


def verify(tree, contract, selection, device=None, options=None):
    """Every difference between the tree and what apply writes, in reading order."""
    tree = Path(tree)
    names = selection.names
    if not names and not asset_wired(selection.declared):
        return asset_verify(
            tree, selection, getattr(selection, "assets", None) or EMPTY_ASSETS
        )
    paths = paths_of(selection.module)
    module = selection.declared
    problems = []
    found = None
    packages = []
    if names:
        try:
            found = source_modules(tree, contract, names)
            modules_of = [m for name in names for m in found[name]]
            packages, _ = installed(modules_of) if modules_of else ([], [])
        except IntegrationError as error:
            return [str(error)]
        try:
            wanted = manifest_text(contract, names)
            if (tree / paths["manifest"]).read_text(encoding="utf-8") != wanted:
                problems.append(
                    f"{paths['manifest']}: does not match the contract, re-run apply"
                )
        except OSError:
            problems.append(f"{paths['manifest']}: missing")
    if packages:
        try:
            if (tree / paths["product"]).read_text(encoding="utf-8") != product_text(
                packages
            ):
                problems.append(
                    f"{paths['product']}: does not match the modules of the "
                    f"Android.bp files ({', '.join(packages)}), re-run apply"
                )
        except OSError:
            problems.append(f"{paths['product']}: missing")
    if module is not None:
        dest = tree / EXTRA / selection.module
        for source, relative in module.get("overlay", []):
            copy = dest / relative
            try:
                text = copy.read_text(encoding="utf-8")
            except OSError:
                problems.append(f"{copy.relative_to(tree)}: missing")
                continue
            if text != source.read_text(encoding="utf-8"):
                problems.append(
                    f"{copy.relative_to(tree)}: not this repository's file, re-run apply"
                )
        if module.get("options"):
            conf = dest / CONF_NAME
            try:
                values = conf_values(module, conf)
            except IntegrationError as error:
                problems.append(str(error))
                values = None
            if values is not None:
                for key in module["options"]:
                    if key not in values:
                        problems.append(
                            f"{conf.relative_to(tree)}: no {key}: re-run apply"
                        )
        if generator(selection) == "apps":
            try:
                problems.extend(apps_module.verify(dest, selection.apps))
            except apps_module.AppsError as error:
                problems.append(str(error))
        if generator(selection) == "pc-image":
            try:
                pc_image.verify(tree, selection.module)
            except pc_image.PcImageError as error:
                problems.append(str(error))
    if packages or not names:
        try:
            if paths["inherit"] not in (tree / EXTRA / "product.mk").read_text(
                encoding="utf-8"
            ):
                problems.append(
                    f"{EXTRA / 'product.mk'}: does not inherit {paths['product']}"
                )
        except OSError:
            problems.append(f"{EXTRA / 'product.mk'}: missing")
        try:
            included, product_makefiles = product_inherit_state(tree, device)
        except IntegrationError as error:
            problems.append(str(error))
        else:
            if not included:
                names_of = ", ".join(
                    path.relative_to(tree).as_posix() for path in product_makefiles
                )
                problems.append(
                    f"no makefile the product build reads includes {PRODUCT_INCLUDE} "
                    f"(vendor/*/config or {names_of}): re-run apply to add "
                    f"'{INHERIT_PRODUCT}' to the device product makefile"
                )
    try:
        board = (tree / BOARD).read_text(encoding="utf-8")
    except OSError:
        board = ""
        problems.append(f"{BOARD}: missing")
    if paths["begin"] not in board:
        problems.append(f"{BOARD}: this repository's block is missing")
    if selection.fragment is not None and selection.fragment.exists():
        fragment = selection.fragment
        try:
            _, configs = kernel_configs(tree, contract)
            copy = configs / fragment.name
            if copy.read_text(encoding="utf-8") != fragment.read_text(encoding="utf-8"):
                problems.append(
                    f"{copy.relative_to(tree)}: not the fragment of this repository"
                )
        except (IntegrationError, OSError) as error:
            problems.append(str(error))
        if f"TARGET_KERNEL_CONFIG += {fragment.name}" not in board:
            problems.append(
                f"{BOARD}: does not append {fragment.name} to TARGET_KERNEL_CONFIG"
            )
    daemons = [
        m
        for name in names
        for m in found[name]
        if m["kind"] == "cc_binary"
        and "init_rc" in m["props"]
        and m["props"].get("system_ext_specific") == "true"
    ]
    if daemons:
        try:
            policy = daemon_sepolicy(tree, contract, names, found)
            if f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {policy}" not in board:
                problems.append(f"{BOARD}: does not export {policy}")
        except IntegrationError as error:
            problems.append(str(error))
    verify_overlay_sepolicy(tree, selection, board, problems)
    platform_patches.verify(ROOT, str(tree), [selection.module], problems)
    if names:
        sets, _ = patchset.load_dirs(contract, selection.patches)
        for name in names:
            dest = tree / contract[name]["path"]
            try:
                head = patchset.git_ok("rev-parse", "HEAD", cwd=str(dest)).strip()
            except projects.ProjectError as error:
                problems.append(str(error))
                continue
            if head != contract[name]["commit"]:
                problems.append(
                    f"{name}: {dest} is at {head}, not at the pin {contract[name]['commit']}"
                )
            files = sets.get(name, [])
            if files:
                state, applied = patchset.set_state(dest, files)
                if state == "off":
                    for patch in files:
                        problems.append(f"{name}: {patch.name} is not applied")
                elif state != "applied":
                    problems.append(
                        f"{name}: {applied} of {len(files)} patches applied: restore and apply"
                    )
            touched = set()
            for patch in sets.get(name, []):
                touched.update(patch_files(patch))
            _, out, _ = patchset.git("diff", "--name-only", cwd=str(dest))
            for changed in out.splitlines():
                if changed and changed not in touched:
                    problems.append(
                        f"{name}: {dest}/{changed} carries a change that no patch "
                        "of this repository makes"
                    )
    return problems


def check_output(tree, product_out, contract, selection):
    """The installed paths of the sources' modules and the kernel's fragment options."""
    tree, out = Path(tree), Path(product_out)
    names = selection.names
    problems = []
    paths = []
    if names:
        try:
            found = source_modules(tree, contract, names)
            _, paths = installed([m for name in names for m in found[name]])
        except IntegrationError as error:
            return [str(error)]
    if generator(selection) == "pc-image":
        try:
            paths = pc_image.installed_paths(
                tree / EXTRA / selection.module / pc_image.IMAGE_SUBDIR
            )
        except pc_image.PcImageError as error:
            problems.append(str(error))
    elif generator(selection):
        paths = apps_module.installed_paths(tree / EXTRA / selection.module)
        if not paths:
            problems.append(f"{EXTRA / selection.module}: no app applied")
    if not out.is_dir():
        raise IntegrationError(f"{out}: no such product output directory")
    for path in paths:
        if not (out / path).exists():
            problems.append(f"{out / path}: missing from the build")
    if selection.fragment is not None and selection.fragment.exists():
        merged = out / "obj/KERNEL_OBJ/.config"
        try:
            text = merged.read_text(encoding="utf-8")
        except OSError:
            return problems + [f"{merged}: no kernel configuration in the build"]
        for option in kernel_config.settings(
            selection.fragment.read_text(encoding="utf-8")
        ):
            if f"{option}=y" not in text:
                problems.append(f"{merged}: {option} is not built in")
    return problems


def adb(serial, *args, capture=False):
    command = ["adb", "-s", serial, *args]
    done = subprocess.run(command, check=False, capture_output=capture, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip() if capture else ""
        raise IntegrationError(
            f"{' '.join(command)}: exit {done.returncode} {detail}".strip()
        )
    return done.stdout if capture else ""


def flash(zip_path, serial):
    """Sideload the zip onto the device in sideload mode; the reboot stays the owner's."""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise IntegrationError(f"{zip_path}: no such file")
    if not ROM_ZIP.match(zip_path.name):
        raise IntegrationError(
            f"{zip_path.name}: not a ROM zip (lineage-<version>-<date>-<type>-<device>.zip)"
        )
    state = adb(serial, "get-state", capture=True).strip()
    if state != "sideload":
        raise IntegrationError(
            f"{serial}: the device is in state {state or 'unknown'}, not sideload: "
            f"run 'adb -s {serial} reboot sideload' first, or enter the recovery's Apply from ADB"
        )
    adb(serial, "sideload", str(zip_path))
    return f"{zip_path.name} sideloaded on {serial}: reboot it yourself"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--contract", default=str(CONTRACT))
    common.add_argument("--patches", default="")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "verify"):
        sub = commands.add_parser(name, parents=[common])
        sub.add_argument("tree")
        sub.add_argument(
            "--module",
            default="",
            help=f"module of the contract (default: {modules.DEFAULT})",
        )
        sub.add_argument("--source", action="append", default=[])
        sub.add_argument("--option", action="append", default=[], metavar="KEY=VALUE")
        sub.add_argument(
            "--apps",
            default="",
            help="JSON object of the apps module: sources, apps and shizuku (see its README)",
        )
        sub.add_argument(
            "--device",
            default="",
            help="device codename (default: the DEVICE env, "
            "else the one device/*/*/AndroidProducts.mk of the tree)",
        )
        sub.add_argument("--bootanimation", default="")
        sub.add_argument("--recovery-images", default="", dest="recovery_images")
        sub.add_argument("--recovery-colors", default="", dest="recovery_colors")
        sub.add_argument("--diagnostics", default="")
    out = commands.add_parser("check-output", parents=[common])
    out.add_argument("product_out")
    out.add_argument("--tree", required=True)
    out.add_argument("--module", default="")
    out.add_argument("--source", action="append", default=[])
    out.add_argument("--option", action="append", default=[], metavar="KEY=VALUE")
    flash_cmd = commands.add_parser("flash")
    flash_cmd.add_argument("zip")
    flash_cmd.add_argument("--serial", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "flash":
            print(flash(args.zip, args.serial))
            return 0
        contract = projects.load(args.contract)
        missing = sorted(name for name in args.source if name not in contract)
        if missing:
            raise IntegrationError(
                f"no source named {', '.join(missing)} in {args.contract}"
            )
        selection = select(args.contract, args.module, args.source, args.patches)
        options = parse_option_arguments(args.option)
        declared_module = selection.declared
        if options and (declared_module is None or not declared_module.get("options")):
            raise IntegrationError(f"module {selection.module} declares no options")
        if options:
            unknown = sorted(
                key for key in options if key not in declared_module["options"]
            )
            if unknown:
                raise IntegrationError(
                    f"module {selection.module}: no option named {', '.join(unknown)}"
                )
        selection.options = options
        selection.apps = getattr(args, "apps", "")
        if selection.apps and not generator(selection):
            raise IntegrationError(f"module {selection.module} takes no apps")
        if args.command in ("apply", "verify"):
            selection.assets = asset_arguments(args, selection)
        if args.command == "apply":
            device = args.device or os.environ.get("DEVICE")
            packages, wired = install(args.tree, contract, selection, device or None)
            tail = ", ".join(packages) or (
                f"{selection.module} (assets)"
                if is_asset_module(selection.declared)
                else "no source"
            )
            print(f"apply: {args.tree}: {tail}")
            for relative in wired:
                print(f"apply: product inherit added to {relative}")
            return 0
        if args.command == "verify":
            device = args.device or os.environ.get("DEVICE")
            problems = verify(args.tree, contract, selection, device or None)
        else:
            problems = check_output(args.tree, args.product_out, contract, selection)
    except (
        IntegrationError,
        apps_module.AppsError,
        modules.ModuleError,
        projects.ProjectError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    if problems:
        return 1
    print(
        f"{args.command}: {args.tree if args.command == 'verify' else args.product_out}: matches this repository"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
