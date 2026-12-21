#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Place the container kernel fragment where the build reads it, and check it.

The fragment modules/<module>/overlay/kernel/container.config is a file of this
repository (default: modules/linux), but
TARGET_KERNEL_CONFIG names configs relative to <kernel source>/arch/<arch>/configs,
so the build must place it there before the kernel configuration is generated.
In the kernel checkout it stays an untracked file, which repo sync leaves alone.

  kernel_config.py check    [--fragment FILE]
  kernel_config.py install  <tree> <kernel source> <arch> [--fragment FILE]

check reads the fragment offline: every line is a CONFIG_...=y, the required
options are all present, the options the kernel requirement forbids (System V
IPC, value n in the framework compatibility matrices) are absent, and no
option is a module. install writes the fragment
to <tree>/<kernel source>/arch/<arch>/configs/container.config and refuses a tree
that has no such directory or a fragment that does not pass check.
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAGMENT = ROOT / "modules/linux/overlay/kernel/container.config"
NAME = "container.config"
# The options pc-containerd needs, and why each one: see the fragment's header.
REQUIRED = (
    "CONFIG_USER_NS",
    "CONFIG_PID_NS",
    "CONFIG_POSIX_MQUEUE",
    "CONFIG_IPC_NS",
    "CONFIG_CGROUP_PIDS",
    "CONFIG_SECURITY_LANDLOCK",
)
# The Android build pins System V IPC out of the device kernel: every framework
# compatibility matrix of the tree (system/etc/vintf/compatibility_matrix.*.xml)
# requires CONFIG_SYSVIPC=n, and the vintf check of the ROM build fails while
# the kernel has it set (run 50670390021: "No compatible kernel requirement
# found (kernel FCM version = 7) ... CONFIG_SYSVIPC, value = y but required n").
# The container's CLONE_NEWIPC does not need it: IPC_NS depends on
# SYSVIPC || POSIX_MQUEUE (init/Kconfig), so the message queues alone keep it.
FORBIDDEN = (
    (
        "CONFIG_SYSVIPC",
        "the kernel requirement (framework compatibility matrix level 7) is CONFIG_SYSVIPC=n; IPC namespaces keep working through CONFIG_POSIX_MQUEUE",
    ),
)
SETTING = re.compile(r"^(CONFIG_[A-Z0-9_]+)=(.*)$")


class FragmentError(Exception):
    """The fragment or the kernel source cannot be used."""


def settings(text):
    """{option: value} of the fragment, every line checked."""
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = SETTING.match(stripped)
        if match is None:
            raise FragmentError(
                f"line {number}: not a CONFIG_...=value line: {stripped}"
            )
        option, value = match.groups()
        if option in values:
            raise FragmentError(f"line {number}: {option} is set twice")
        values[option] = value
    return values


def problems(text):
    """The reasons this fragment is not usable, in reading order."""
    found = []
    try:
        values = settings(text)
    except FragmentError as error:
        return [str(error)]
    for option in REQUIRED:
        if option not in values:
            found.append(f"{option} is missing")
    for option, reason in FORBIDDEN:
        value = values.get(option)
        if value is not None:
            found.append(f"{option}={value}: {reason}")
    for option, value in values.items():
        if value != "y":
            found.append(
                f"{option}={value}: the fragment only builds options in (=y); a module (=m) "
                "would have to be listed in the device's modules.load to be loaded"
            )
    return found


def resolve(tree, source, arch):
    """The configs directory of the kernel source inside the tree."""
    if not source or source.startswith("/") or ".." in Path(source).parts:
        raise FragmentError(
            f"{source!r}: the kernel source must be a relative path inside the tree"
        )
    if not arch or "/" in arch or arch in (".", ".."):
        raise FragmentError(f"{arch!r}: not an architecture name")
    directory = Path(tree) / source / "arch" / arch / "configs"
    if not directory.is_dir():
        raise FragmentError(
            f"{directory}: no kernel configs directory (is {source} the kernel source, "
            f"and {arch} its architecture?)"
        )
    return directory


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fragment", default=FRAGMENT)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", parents=[common])
    install = commands.add_parser("install", parents=[common])
    install.add_argument("tree")
    install.add_argument("source")
    install.add_argument("arch")
    args = parser.parse_args(argv)

    fragment = Path(args.fragment)
    try:
        text = fragment.read_text(encoding="utf-8")
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    found = problems(text)
    if found:
        for problem in found:
            print(f"FAIL {fragment}: {problem}", file=sys.stderr)
        return 1
    if args.command == "check":
        print(f"check: {fragment}: {len(settings(text))} option(s), all built in")
        return 0
    try:
        directory = resolve(args.tree, args.source, args.arch)
    except FragmentError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    target = directory / NAME
    target.write_text(text, encoding="utf-8")
    print(f"install: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
