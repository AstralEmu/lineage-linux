#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Apply, undo and read out the platform patches of the extension modules.

A platform patch set is one module's modules/<name>/platform-patches/
directory: the patches the module applies to the tree's system/sepolicy, in
file-name order. The platform policy is not a source of the contract (no pin
replaces the tree's own project), so a set cannot ride tools/patchset.py; it
applies at integration time, next to the patch sets of the pinned sources, and
comes off before every repo sync like they do, with tools/patchset.py carrying
the whole set state.

The sets are the base layer of the policy: the set of one module is a legal
pre-image for the set of another (the files they patch may overlap: the
shared neverallow sets carry several modules' lines), and the run
(use_linux_android) applies the sets before any module tooling of the plan,
so a module's own policy patcher (the apps module and its neverallow patch)
stacks on top of them. A modification on a set's files that no applied set
of the stack explains is still refused. The restore is safe on a tree that carries no platform
patch, and it runs quietly on a system/sepolicy the tree does not have yet.

The set the linux module carries (L18) declares the runtime domain of
pc-containerd in platform private policy and withdraws that one domain from
the neverallows it needs: a system_ext type cannot be named from platform
private policy, and a new public attribute is refused past the API freeze.
tools/integrate.py apply runs this tool; every verify of the tree expects the
sets applied.

  platform_patches.py apply    <tree> [--module NAME]...
  platform_patches.py restore  <tree> [--module NAME]...
  platform_patches.py status   <tree> [--module NAME]...
  platform_patches.py check    [--module NAME]...

Exit status: 0 success, 1 a check failed, 2 the layout or an argument is
unusable.
"""

import argparse
import sys
from pathlib import Path

import patchset

ROOT = Path(__file__).resolve().parent.parent
SEPOLICY = Path("system") / "sepolicy"


def patch_files(directory: Path) -> list[Path]:
    """The patch files of one platform patch set, in apply order.

    A set holds nothing but NNNN-name.patch files: a loose .patch file, any
    other entry and a file that is not a git patch are layout problems, and an
    empty directory is no set.
    """
    if not directory.is_dir():
        raise patchset.CheckError(f"{directory}: no platform patch directory")
    files: list[Path] = []
    problems: list[str] = []
    for entry in sorted(directory.iterdir()):
        if entry.suffix != ".patch":
            problems.append(f"{entry.name}: not a .patch file")
        elif patchset.ORDER.fullmatch(entry.name) is None:
            problems.append(
                f"{entry.name}: the name must be NNNN-<slug>.patch"
                " (the four digits order the set)"
            )
        elif entry.is_symlink() or not entry.is_file():
            problems.append(f"{entry.name}: not a regular file")
        else:
            found = patchset.patch_problems(entry)
            problems.extend(f"{entry.name}: {line}" for line in found)
            files.append(entry)
    if not files:
        problems.append("the platform patch set is empty")
    if problems:
        raise patchset.CheckError(f"{directory}: " + "; ".join(problems))
    return files


def selected(
    stack: Path, names: list[str] | None = None
) -> list[tuple[str, list[Path]]]:
    """[(module, patch files)] of the modules that carry platform patches.

    A module filters itself out with no platform-patches directory; unknown
    names are refused, so a typo cannot silently apply nothing.
    """
    if names:
        unknown = sorted(
            name for name in names if not (stack / "modules" / name).is_dir()
        )
        if unknown:
            raise patchset.projects.ProjectError(
                "no module directory named " + ", ".join(unknown)
            )
    sets: list[tuple[str, list[Path]]] = []
    for directory in sorted((stack / "modules").glob("*/platform-patches")):
        name = directory.parent.name
        if names and name not in names:
            continue
        sets.append((name, patch_files(directory)))
    return sets


def require_clean_or_stacked(
    dest: Path, stack: Path, name: str, files: list[Path]
) -> None:
    """Refuse anything on the set's files but the pristine state and the applied sets.

    patchset.require_clean answers for a set applied to a project at its
    pin; the platform policy is one tree whose base layer is the stack
    itself. The applied sets of the other modules are the legal pre-image of
    a set (the hunks compose, then the content check of the apply has the
    word), and the run orders the sets before the module tooling, so what
    stands on a set's files is the pin state, the other sets, or an edit
    nobody of the stack explains -- and only the last one refuses. It runs
    on a dirty tree only: the clean applies never read the other sets.
    """
    lines = patchset.changes_in(dest, files)
    if not lines:
        return
    covered: set[str] = set()
    for other, other_files in selected(stack):
        if other != name and patchset.whole_set(dest, other_files) == "applied":
            covered.update(patchset.patched_paths(other_files))
    # A rename line or a quoted path (a space in a file name) reads as an
    # unknown path and refuses; git apply renames nothing, and the policy
    # patches rename no file. The status column ends at the first space
    # either way (changes_in strips the whole output, so the first line
    # carries its status without its leading space).
    left = [line for line in lines if line.split(" ", 1)[-1] not in covered]
    if left:
        detail = left[0].strip() + (
            f" (and {len(left) - 1} more)" if len(left) > 1 else ""
        )
        raise patchset.CheckError(f"{dest}: modified before apply: {detail}")


def dest_of(tree: str) -> Path | None:
    """system/sepolicy of the tree, or None before its first sync."""
    dest = Path(tree) / SEPOLICY
    if not dest.is_dir():
        return None
    return dest


def checkout(dest: Path) -> None:
    """Refuse anything but the policy checkout of a synced tree."""
    if patchset.git("rev-parse", "--git-dir", cwd=str(dest))[0] != 0:
        raise patchset.CheckError(f"{dest}: not a git checkout of system/sepolicy")


def states(stack: Path, tree: str, names: list[str] | None = None) -> dict[str, str]:
    """{module: applied|off|moved} of the sets, for the tools and tests."""
    sets = selected(stack, names)
    if not sets:
        return {}
    dest = dest_of(tree)
    if dest is None:
        raise patchset.CheckError(f"{Path(tree) / SEPOLICY}: no system/sepolicy")
    checkout(dest)
    return {name: patchset.whole_set(dest, files) for name, files in sets}


def apply_tree(
    stack: Path, tree: str, names: list[str] | None = None, out=print
) -> None:
    """Apply every set of the stack that the tree does not carry yet."""
    sets = selected(stack, names)
    if not sets:
        return
    dest = dest_of(tree)
    if dest is None:
        # A tree without the platform policy cannot build anyway; the patch is
        # stateless for it and verify still reports nothing to have applied.
        return
    checkout(dest)
    for name, files in sets:
        state = patchset.whole_set(dest, files)
        if state == "applied":
            out(f"{name}: the platform patches are already applied")
            continue
        if state != "off":
            raise patchset.CheckError(
                f"{name}: platform patches {state} in {dest}: restore first"
            )
        require_clean_or_stacked(dest, stack, name, files)
        patchset.apply_set(dest, files)
        out(f"{name}: {len(files)} platform patch(es) applied")


def restore_tree(
    stack: Path, tree: str, names: list[str] | None = None, out=print
) -> None:
    """Take every set of the stack off; quiet before the first sync or on a
    tree whose policy is not a checkout (nothing of the module is on it)."""
    sets = selected(stack, names)
    if not sets:
        return
    dest = dest_of(tree)
    if dest is None:
        return
    if patchset.git("rev-parse", "--git-dir", cwd=str(dest))[0] != 0:
        return
    # The sets stack, so they come off in the reverse of the apply order:
    # a later set may stand on the files of an earlier one, and the earlier
    # one reads as moved until the later one is off (selected answers them
    # sorted, the apply order of an unfiltered restore).
    pending = list(reversed(sets))
    for index, (name, files) in enumerate(pending):
        besides = set()
        for _other, other_files in pending[index + 1 :]:
            besides.update(patchset.patched_paths(other_files))
        restored, _ = patchset.restore_set(dest, files, besides=besides or None)
        out(f"{name}: {restored} platform patch(es) restored")


def verify(
    stack: Path, tree: str, names: list[str] | None, problems: list[str]
) -> None:
    """Extend the problem list of integrate.py verify with the set states.

    A tree the platform policy has not reached yet (a test fixture, a
    policyless tree the build refuses anyway) reports nothing: the sets are
    stateless for it.
    """
    try:
        sets = selected(stack, names)
    except patchset.projects.ProjectError:
        # A module the stack does not carry (a fixture, another module) has no
        # platform patch to read: integrate names the stack it runs with.
        return
    if not sets:
        return
    dest = dest_of(tree)
    if dest is None:
        return
    if patchset.git("rev-parse", "--git-dir", cwd=str(dest))[0] != 0:
        problems.append(f"{dest}: not a git checkout of system/sepolicy")
        return
    for name, files in sets:
        state = patchset.whole_set(dest, files)
        if state != "applied":
            problems.append(f"{name}: platform patches {state} in {dest}: re-run apply")


def check(stack: Path, names: list[str] | None = None, out=print) -> None:
    """The layout of the stack's sets, offline."""
    for name, files in selected(stack, names):
        out(f"{name}: {len(files)} platform patch(es)")


def main(argv: list[str] | None = None) -> int:
    """The CLI; 0 success, 1 a failed check, 2 an unusable argument or layout."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    where = argparse.ArgumentParser(add_help=False)
    where.add_argument("--module", action="append", default=[])
    for name in ("apply", "restore", "status"):
        sub = commands.add_parser(name)
        sub.add_argument("tree")
        sub.add_argument("--module", action="append", default=[])
    commands.add_parser("check", parents=[where])
    args = parser.parse_args(argv)
    names = args.module or None
    try:
        if args.command == "check":
            check(ROOT, names)
        elif args.command == "apply":
            apply_tree(ROOT, args.tree, names)
        elif args.command == "restore":
            restore_tree(ROOT, args.tree, names)
        else:
            for name, state in sorted(states(ROOT, args.tree, names).items()):
                print(f"{name}: {state}")
    except patchset.CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except patchset.projects.ProjectError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
