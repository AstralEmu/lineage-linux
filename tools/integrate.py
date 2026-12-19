#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Integrate the Linux stack of the contract into a synced LineageOS tree, and check it.

The tree is built by the build system, never by hand: the local manifest of the
chosen sources, the patch sets of this repository, the product fragment that
installs every app and daemon they declare, the board settings they need and the
kernel fragment are all written here. Every name comes from contract/interfaces.json
and from the Android.bp files of the sources, none is written by hand.

  integrate.py apply        <tree> --source NAME [--source NAME]...
  integrate.py verify       <tree> --source NAME [--source NAME]...
  integrate.py check-output <product-out> --source NAME... [--tree TREE]
  integrate.py flash        <zip> --serial SERIAL

apply is idempotent: a patch already applied is left alone, a file already written
is rewritten with the same content. verify reads the tree and reports every
difference, so a build is started only on a tree that matches this repository.
check-output reads a finished build: every module of the sources is at the path
its Android.bp gives it, and the kernel carries the fragment's options. flash
sideloads a ROM zip onto one device and stops; rebooting it is the owner's step.

Exit status: 0 success, 1 a check failed, 2 the contract, a source or an argument
is unusable.
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import kernel_config
import local_manifest
import patchset
import projects

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract/interfaces.json"
PATCHES = ROOT / "patches"
FRAGMENT = ROOT / "overlay/kernel/container.config"
# The local manifest of this repository is one file; repo reads every *.xml below
# .repo/local_manifests, so a tree patched by hand earlier must not keep another.
MANIFEST = Path(".repo/local_manifests/linux.xml")
EXTRA = Path("vendor/extra")
PRODUCT = EXTRA / "linux/product.mk"
BOARD = EXTRA / "BoardConfigExtra.mk"
INHERIT = "$(call inherit-product-if-exists, vendor/extra/linux/product.mk)"
# LineageOS inherits vendor/extra/product.mk from vendor/lineage/config/common.mk;
# other AOSP-based ROMs do not, so when no makefile the product build reads includes
# it, the inherit is added to the device product makefile instead.
INHERIT_PRODUCT = "$(call inherit-product-if-exists, vendor/extra/product.mk)"
PRODUCT_INCLUDE = "vendor/extra/product.mk"
PRODUCT_BEGIN = "# >>> linux (product): written by tools/integrate.py, re-run it instead of editing this block"
PRODUCT_END = "# <<< linux (product)"
LOCAL_DIR_MK = re.compile(r"\$\(LOCAL_DIR\)/([^\s:]+\.mk)")
BEGIN = "# >>> linux: written by tools/integrate.py, re-run it instead of editing this block"
END = "# <<< linux"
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
    the source: a daemon sits next to its own Blueprint file, in a subdirectory."""
    found = {}
    for name in names:
        path = contract[name]["path"]
        if not path:
            raise IntegrationError(f"{name}: the contract gives it no path in the tree")
        blueprints = sorted((Path(tree) / path).rglob("Android.bp"))
        if not blueprints:
            raise IntegrationError(f"{Path(tree) / path}: no Android.bp")
        modules = []
        for bp in blueprints:
            try:
                text = bp.read_text(encoding="utf-8")
            except OSError as error:
                raise IntegrationError(f"{name}: {error}") from error
            for module in soong_modules(text):
                module["file"] = bp
                modules.append(module)
        if not modules:
            raise IntegrationError(f"{Path(tree) / path}: no module block")
        found[name] = modules
    return found


def installed(modules):
    """The PRODUCT_PACKAGES entry and the installed paths of every app and daemon:
    an android_app, or a cc_binary that declares an init service (init_rc). A binary
    without one, such as a tool of a dependency source, is not part of the product."""
    packages, paths = [], []
    for module in modules:
        kind, name, props = module["kind"], module["name"], module["props"]
        if kind != "android_app" and not (kind == "cc_binary" and "init_rc" in props):
            continue
        packages.append(name)
        if props.get("system_ext_specific") != "true":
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
        init_rc = props.get("init_rc", "")
        for rc in re.findall(r'"?([A-Za-z0-9_.-]+\.rc)"?', init_rc):
            paths.append(f"system_ext/etc/init/{rc}")
    if not packages:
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


def board_block(lines):
    return "\n".join([BEGIN, *lines, END]) + "\n"


def board_text(current, lines):
    """The board file with this repository's block replaced, its other lines kept."""
    if BEGIN in current:
        head, rest = current.split(BEGIN, 1)
        tail = rest.split(END, 1)[1] if END in rest else ""
        body = head + board_block(lines) + tail.lstrip("\n")
    else:
        if current:
            body = (
                current
                + ("" if current.endswith("\n") else "\n")
                + "\n"
                + board_block(lines)
            )
        else:
            body = board_block(lines)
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


def product_inherit_text(current):
    """The product makefile with this repository's inherit block at its end."""
    block = f"{PRODUCT_BEGIN}\n{INHERIT_PRODUCT}\n{PRODUCT_END}\n"
    if PRODUCT_BEGIN in current:
        head, rest = current.split(PRODUCT_BEGIN, 1)
        tail = rest.split(PRODUCT_END, 1)[1] if PRODUCT_END in rest else ""
        return head + block + tail.lstrip("\n")
    if not current:
        return block
    return current + ("" if current.endswith("\n") else "\n") + "\n" + block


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


def patch_files(patch):
    """The files a patch changes, read from its own headers."""
    names = set()
    for line in patch.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(("--- ", "+++ ")) and line[4:].split("\t")[0] != "/dev/null":
            name = line[4:].split("\t")[0]
            names.add(name[2:] if name[:2] in ("a/", "b/") else name)
    return names


def apply_patches(tree, contract, patches, names):
    """Apply the sets of the named sources; a set already applied is left alone."""
    sets, problems = patchset.load_sets(contract, patches)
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
        patchset.require_clean(dest, "apply")
        patchset.apply_set(dest, files)


def install(tree, contract, patches, names, device=None):
    tree = Path(tree)
    if not (tree / ".repo").is_dir():
        raise IntegrationError(f"{tree}: not a synced tree (no .repo)")
    modules = source_modules(tree, contract, names)
    packages, _ = installed([m for name in names for m in modules[name]])
    apply_patches(tree, contract, patches, names)
    manifest = tree / MANIFEST
    ensure(manifest, manifest_text(contract, names))
    ensure(tree / PRODUCT, product_text(packages))
    inherit = tree / EXTRA / "product.mk"
    current = inherit.read_text(encoding="utf-8") if inherit.exists() else ""
    if INHERIT not in current:
        ensure(
            inherit,
            current
            + ("" if not current or current.endswith("\n") else "\n")
            + INHERIT
            + "\n",
        )
    included, product_makefiles = product_inherit_state(tree, device)
    wired = []
    if not included:
        for path in product_makefiles:
            text = path.read_text(encoding="utf-8")
            ensure(path, product_inherit_text(text))
            wired.append(path.relative_to(tree).as_posix())
    lines = []
    if FRAGMENT.exists():
        _, configs = kernel_configs(tree, contract)
        directory = configs.relative_to(tree).as_posix()
        ensure(
            tree / directory / kernel_config.NAME, FRAGMENT.read_text(encoding="utf-8")
        )
        lines.append(f"TARGET_KERNEL_CONFIG += {kernel_config.NAME}")
        lines.append(f"# {FRAGMENT.name} is copied to {directory} before the build.")
    lines.append(
        f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {daemon_sepolicy(tree, contract, names, modules)}"
    )
    board = tree / BOARD
    ensure(
        board,
        board_text(board.read_text(encoding="utf-8") if board.exists() else "", lines),
    )
    return packages, wired


def verify(tree, contract, patches, names, device=None):
    """Every difference between the tree and what apply writes, in reading order."""
    tree = Path(tree)
    problems = []
    try:
        modules = source_modules(tree, contract, names)
        packages, _ = installed([m for name in names for m in modules[name]])
    except IntegrationError as error:
        return [str(error)]
    try:
        wanted = manifest_text(contract, names)
        if (tree / MANIFEST).read_text(encoding="utf-8") != wanted:
            problems.append(f"{MANIFEST}: does not match the contract, re-run apply")
    except OSError:
        problems.append(f"{MANIFEST}: missing")
    try:
        if (tree / PRODUCT).read_text(encoding="utf-8") != product_text(packages):
            problems.append(
                f"{PRODUCT}: does not match the modules of the Android.bp files "
                f"({', '.join(packages)}), re-run apply"
            )
    except OSError:
        problems.append(f"{PRODUCT}: missing")
    try:
        if INHERIT not in (tree / EXTRA / "product.mk").read_text(encoding="utf-8"):
            problems.append(f"{EXTRA / 'product.mk'}: does not inherit {PRODUCT}")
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
    if BEGIN not in board:
        problems.append(f"{BOARD}: this repository's block is missing")
    if FRAGMENT.exists():
        try:
            _, configs = kernel_configs(tree, contract)
            copy = configs / kernel_config.NAME
            if copy.read_text(encoding="utf-8") != FRAGMENT.read_text(encoding="utf-8"):
                problems.append(
                    f"{copy.relative_to(tree)}: not the fragment of this repository"
                )
        except (IntegrationError, OSError) as error:
            problems.append(str(error))
        if f"TARGET_KERNEL_CONFIG += {kernel_config.NAME}" not in board:
            problems.append(
                f"{BOARD}: does not append {kernel_config.NAME} to TARGET_KERNEL_CONFIG"
            )
    try:
        policy = daemon_sepolicy(tree, contract, names, modules)
        if f"SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS += {policy}" not in board:
            problems.append(f"{BOARD}: does not export {policy}")
    except IntegrationError as error:
        problems.append(str(error))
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
        sets, _ = patchset.load_sets(contract, patches)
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
                    f"{name}: {dest}/{changed} carries a change that no patch of this repository makes"
                )
    return problems


def check_output(tree, product_out, contract, names):
    """The installed paths of the sources' modules and the kernel's fragment options."""
    tree, out = Path(tree), Path(product_out)
    problems = []
    try:
        modules = source_modules(tree, contract, names)
        _, paths = installed([m for name in names for m in modules[name]])
    except IntegrationError as error:
        return [str(error)]
    if not out.is_dir():
        raise IntegrationError(f"{out}: no such product output directory")
    for path in paths:
        if not (out / path).exists():
            problems.append(f"{out / path}: missing from the build")
    if FRAGMENT.exists():
        merged = out / "obj/KERNEL_OBJ/.config"
        try:
            text = merged.read_text(encoding="utf-8")
        except OSError:
            return problems + [f"{merged}: no kernel configuration in the build"]
        for option in kernel_config.REQUIRED:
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
    common.add_argument("--patches", default=str(PATCHES))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "verify"):
        sub = commands.add_parser(name, parents=[common])
        sub.add_argument("tree")
        sub.add_argument("--source", action="append", required=True)
        sub.add_argument(
            "--device",
            default="",
            help="device codename (default: ASTRALOID_DEVICE or DEVICE env, "
            "else the one device/*/*/AndroidProducts.mk of the tree)",
        )
    out = commands.add_parser("check-output", parents=[common])
    out.add_argument("product_out")
    out.add_argument("--tree", required=True)
    out.add_argument("--source", action="append", required=True)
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
        if args.command == "apply":
            device = (
                args.device
                or os.environ.get("ASTRALOID_DEVICE")
                or os.environ.get("DEVICE")
            )
            packages, wired = install(
                args.tree, contract, Path(args.patches), args.source, device or None
            )
            print(f"apply: {args.tree}: {', '.join(packages)}")
            for relative in wired:
                print(f"apply: product inherit added to {relative}")
            return 0
        if args.command == "verify":
            device = (
                args.device
                or os.environ.get("ASTRALOID_DEVICE")
                or os.environ.get("DEVICE")
            )
            problems = verify(
                args.tree, contract, Path(args.patches), args.source, device or None
            )
        else:
            problems = check_output(args.tree, args.product_out, contract, args.source)
    except (IntegrationError, projects.ProjectError) as error:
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
