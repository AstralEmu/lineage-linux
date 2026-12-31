#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Apply the patch sets of this repository to the projects they patch, and undo them.

A patch set is one module's directory patches/<source>/: the git patches this
repository applies to one project of the contract, in file-name order. The
contract names every module, its patch directory, every project, its pin and,
for a synced tree, the path it takes there; nothing here knows a device, a tree
path or a ticket. Without --patches the sets of every declared module are read;
--patches reads one directory instead (legacy layout and tests), read from the
repository that holds the contract. check reads the
layout offline and refuses a loose patch, a set with no source, an empty set and
a file that is not a git patch; a patch that no longer applies stops the run,
names it, and leaves the checkout as it was.

  patchset.py check    [--contract FILE] [--patches DIR]
  patchset.py list     [--contract FILE] [--patches DIR]
  patchset.py apply    (--cache DIR | --tree DIR) [--source NAME]... [--any-revision]
  patchset.py restore  (--cache DIR | --tree DIR) [--source NAME]...
  patchset.py status   (--cache DIR | --tree DIR)

--cache holds one checkout per project under DIR, fetched at its pin; apply
leaves the patches applied there and restore takes them back off. --tree is a
synced tree: each project is patched at the path the contract gives it, and its
HEAD must be the pin unless --any-revision says otherwise, so a patch is never
silently applied to sources it was not written against. restore is safe to run
on a tree that carries no patch (the build calls it before every sync). Every
apply records the patches it applied in the checkout's git directory
(patchsets/<source> there), and restore reverses that record first, so the
patches come off even when their files changed between pins; a record that
describes nothing is dropped. Status
checks see the files the set patches only: another tool may patch the same
repository, and its changes to other files are neither refused nor undone.

Exit status: 0 success, 1 a check failed, 2 the contract or the layout is unusable.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import module_registry as modules
import projects

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract/interfaces.json"
PATCHES = ROOT / "modules" / modules.DEFAULT / "patches"
# Four digits order a set: the file-name order is the order they are applied in.
ORDER = re.compile(r"^[0-9]{4}-[^\s/]+\.patch$")


class CheckError(Exception):
    """A patch set does not match the sources it is applied to."""


def git(*args, cwd=None):
    """Run git; return (returncode, stdout, stderr) instead of raising."""
    done = subprocess.run(
        ["git", *args], check=False, cwd=cwd, capture_output=True, text=True
    )
    return done.returncode, done.stdout, done.stderr


def git_ok(*args, cwd=None):
    code, out, err = git(*args, cwd=cwd)
    if code != 0:
        where = f" in {cwd}" if cwd else ""
        raise projects.ProjectError(
            f"git {' '.join(args)}{where}: {err.strip() or out.strip()}"
        )
    return out


def patch_problems(path):
    """The reasons this file is not a usable git patch, in reading order."""
    data = path.read_bytes()
    if not data:
        return ["the file is empty"]
    problems = []
    if not data.endswith(b"\n"):
        problems.append("the file does not end with a newline (truncated?)")
    if b"\r\n" in data:
        problems.append("the file has CRLF line endings")
    if b"\ndiff --git " not in data and not data.startswith(b"diff --git "):
        problems.append('no "diff --git" header')
    for line in data.split(b"\n"):
        if not line.startswith((b"--- ", b"+++ ")):
            continue
        target = line[4:].split(b"\t")[0].decode("utf-8", "replace")
        if target == "/dev/null":
            continue
        name = target[2:] if target[:2] in ("a/", "b/") else target
        if not name or name.startswith("/") or ".." in name.split("/"):
            problems.append(f"the header names an absolute or escaping path: {target}")
    return problems


def load_sets(contract, patches):
    """{source: [patch paths in order]} plus every layout problem found."""
    if not patches.is_dir():
        raise projects.ProjectError(f"{patches}: no patch directory")
    sets, problems = {}, []
    for entry in sorted(patches.iterdir()):
        if entry.is_symlink():
            problems.append(f"{entry.name}: a patch set is a directory, not a link")
            continue
        if entry.name.startswith("."):
            problems.append(f"{entry.name}: a hidden entry is not a patch set")
            continue
        if not entry.is_dir():
            problems.append(
                f"{entry.name}: a loose patch; it belongs in patches/<source>/"
            )
            continue
        if entry.name not in contract:
            problems.append(f"{entry.name}: no source of this name in the contract")
        files = sorted(p for p in entry.iterdir() if p.suffix == ".patch")
        for other in sorted(p for p in entry.iterdir() if p.suffix != ".patch"):
            problems.append(f"{entry.name}/{other.name}: not a .patch file")
        if not files:
            problems.append(f"{entry.name}: the patch set is empty")
        for patch in files:
            if patch.is_symlink() or not patch.is_file():
                problems.append(f"{entry.name}/{patch.name}: not a regular file")
                continue
            if not ORDER.match(patch.name):
                problems.append(
                    f"{entry.name}/{patch.name}: the name must be NNNN-<slug>.patch "
                    "(the four digits order the set)"
                )
            for problem in patch_problems(patch):
                problems.append(f"{entry.name}/{patch.name}: {problem}")
        sets[entry.name] = files
    return sets, problems


def chosen(sets, contract, only):
    if not only:
        return sorted(sets)
    missing = sorted(name for name in only if name not in contract)
    if missing:
        raise projects.ProjectError(
            f"no source named {', '.join(missing)} in the contract"
        )
    empty = sorted(name for name in only if name not in sets)
    if empty:
        raise projects.ProjectError(f"no patch set for {', '.join(empty)}")
    return sorted(set(only))


def cache_checkout(cache, name, source):
    """The project checked out at its pin under cache, fetched on first use."""
    dest = cache / name
    if not (dest / ".git").exists():
        dest.mkdir(parents=True, exist_ok=True)
        git_ok("init", "-q", str(dest))
        git_ok(
            "fetch",
            "-q",
            "--depth",
            "1",
            source["url"],
            source["commit"],
            cwd=str(dest),
        )
        git_ok("checkout", "-q", "FETCH_HEAD", cwd=str(dest))
    head = git_ok("rev-parse", "HEAD", cwd=str(dest)).strip()
    if head != source["commit"]:
        raise CheckError(
            f"{name}: {dest} is at {head}, not at the pin {source['commit']}: remove it"
        )
    return dest


def tree_checkout(dest, name, source, any_revision):
    """The project of a synced tree, refused when it is not at its pin."""
    if not dest.is_dir():
        raise projects.ProjectError(
            f"{dest}: the contract path of {name} is missing from the tree"
        )
    if git("rev-parse", "--show-toplevel", cwd=str(dest))[0] != 0:
        raise projects.ProjectError(f"{dest}: not a git checkout ({name})")
    head = git_ok("rev-parse", "HEAD", cwd=str(dest)).strip()
    if not any_revision and head != source["commit"]:
        raise CheckError(
            f"{name}: {dest} is at {head}, not at the pin {source['commit']}: "
            "sync, move the pin with the patches, or pass --any-revision"
        )
    return dest


def patched_paths(files):
    """The repository paths the patches of a set touch, from their diff headers.

    A repository can be patched by more than one tool (frameworks/base takes the
    branding patches of the ROM and the launcher patch of the Linux modules): what
    a set answers for is the files it patches, not the whole working tree.
    """
    paths = set()
    for patch in files:
        text = patch.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("diff --git "):
                paths.update(re.findall(r" [ab]/(\S+)", line))
    return sorted(paths)


def changes_in(dest, files):
    """The git status lines of the files the set patches (empty when clean)."""
    code, out, _ = git(
        "status", "--porcelain", "--", *patched_paths(files), cwd=str(dest)
    )
    if code != 0:
        raise projects.ProjectError(f"{dest}: cannot read the working tree status")
    return out.strip().splitlines()


def require_clean(dest, action, files):
    lines = changes_in(dest, files)
    if lines:
        more = f" (and {len(lines) - 1} more)" if len(lines) > 1 else ""
        raise CheckError(f"{dest}: modified before {action}: {lines[0]}{more}")


def rollback(dest, applied):
    for patch in reversed(applied):
        code, _, err = git("apply", "-R", str(patch), cwd=str(dest))
        if code != 0:
            raise CheckError(
                f"{patch.name}: the rollback failed in {dest}: {err.strip()}; "
                "the checkout was left partly patched"
            )


def git_dir(dest):
    """The absolute git directory holding the checkout at dest."""
    return Path(git_ok("rev-parse", "--absolute-git-dir", cwd=str(dest)).strip())


def record_dir(dest, name):
    """Where the applied patches of a set named name are recorded in the tree."""
    return git_dir(dest) / "patchsets" / name


def recorded(dest, name):
    """The recorded patches of the set, in apply order; [] when none recorded."""
    where = record_dir(dest, name)
    if not where.is_dir():
        return []
    return sorted(patch for patch in where.iterdir() if patch.is_file())


def save_record(dest, name, files):
    """Record the patches the set applied; the tree may outlive the set's files."""
    where = record_dir(dest, name)
    where.mkdir(parents=True, exist_ok=True)
    for patch in files:
        (where / patch.name).write_bytes(patch.read_bytes())


def drop_record(dest, name):
    """Forget the set's record."""
    where = record_dir(dest, name)
    if where.exists():
        shutil.rmtree(where)


def take_off_record(dest, files):
    """Reverse the recorded patches the caller read; return how many were taken off.

    The record says what the tree was given, so it reverses even after the
    set's own files moved to another name or changed between pins; when it
    describes nothing, the tree is judged against the set the caller names, as
    though there were no record.
    """
    if not files:
        return 0
    combined = combined_patch(files)
    try:
        if git("apply", "-R", "--check", str(combined), cwd=str(dest))[0] != 0:
            return 0
    finally:
        combined.unlink()
    # One at a time, last first: in one combined reverse git apply does not undo
    # a file that a patch creates and a later one edits, it leaves it behind.
    taken = []
    for patch in reversed(files):
        code, _, err = git("apply", "-R", str(patch), cwd=str(dest))
        if code != 0:
            for undone in reversed(taken):
                git("apply", str(undone), cwd=str(dest))
            raise CheckError(
                f"{patch.name}: the recorded set failed to reverse in {dest}: "
                f"{err.strip()}"
            )
        taken.append(patch)
    return len(files)


def apply_set(dest, files, name=None):
    applied = []
    for patch in files:
        code, _, err = git("apply", "--check", str(patch), cwd=str(dest))
        if code != 0:
            rollback(dest, applied)
            raise CheckError(f"{patch.name}: does not apply to {dest}: {err.strip()}")
        code, _, err = git("apply", str(patch), cwd=str(dest))
        if code != 0:
            rollback(dest, applied)
            raise CheckError(f"{patch.name}: git apply failed in {dest}: {err.strip()}")
        applied.append(patch)
    if not changes_in(dest, files):
        raise CheckError(f"{dest}: the patches changed nothing")
    if name is not None:
        drop_record(dest, name)
        save_record(dest, name, files)
    return len(applied)


def combined_patch(files):
    """One temporary patch file holding the patches in apply order.

    A set is an ordered chain: a later patch may edit the lines an earlier one
    wrote (0004 of PcWayland changes the README paragraph 0003 added). git apply
    checks a single patch file with cumulative hunks; given several files it
    checks each against the same pre-image, so a dependent patch fails alone.
    The caller removes the file.
    """
    fd, name = tempfile.mkstemp(prefix="patchset-", suffix=".patch")
    with os.fdopen(fd, "wb") as handle:
        for patch in files:
            handle.write(patch.read_bytes())
    return Path(name)


def whole_set(dest, files):
    """State of the ordered set as a whole: applied, off or moved."""
    combined = combined_patch(files)
    try:
        if git("apply", "-R", "--check", str(combined), cwd=str(dest))[0] == 0:
            return "applied"
        if git("apply", "--check", str(combined), cwd=str(dest))[0] == 0:
            return "off"
    finally:
        combined.unlink()
    return "moved"


def set_state(dest, files):
    """("applied" | "off" | "partial", count of patches applied) for integrate."""
    state = whole_set(dest, files)
    if state in ("applied", "off"):
        return state, len(files) if state == "applied" else 0
    applied = sum(
        1
        for patch in files
        if git("apply", "-R", "--check", str(patch), cwd=str(dest))[0] == 0
    )
    return "partial", applied


def restore_set(dest, files, name=None, besides=None):
    """Take the patches off in reverse order; return (restored, already off).

    The record of the last apply describes the checkout even after the set
    changed between pins: when the recorded patches reverse they are taken off,
    the record is dropped, and nothing of the set is left; a record that
    describes nothing is dropped when the set is off, and stays on any refusal.
    besides lists repository paths whose changes are not this restore's
    leftover (a stacking tool restores several sets of the same checkout, the
    later set standing on the files of the earlier one).
    """
    restored, already = 0, 0
    record_files = recorded(dest, name) if name is not None else []
    record = take_off_record(dest, record_files)
    if record:
        restored = record
        # The named set counts as off where the record holds no patch of its
        # name: nothing of that name was applied to the tree.
        shared = len({patch.name for patch in record_files} & {p.name for p in files})
        already = len(files) - shared
    else:
        state = whole_set(dest, files)
        if state == "applied":
            for patch in reversed(files):
                code, _, err = git("apply", "-R", str(patch), cwd=str(dest))
                if code != 0:
                    raise CheckError(
                        f"{patch.name}: git apply -R failed in {dest}: {err.strip()}"
                    )
                restored += 1
        elif state == "off":
            already = len(files)
        else:
            # A partly applied set (an apply killed midway, or a tree left by an
            # older pin) or a moved checkout. A pin can add patches anywhere in
            # the order, so the applied ones are not always the leading ones:
            # peel from the last one and take off each patch that reverses; what
            # is absent does not reverse.
            for patch in reversed(files):
                if git("apply", "-R", "--check", str(patch), cwd=str(dest))[0] != 0:
                    continue
                code, _, err = git("apply", "-R", str(patch), cwd=str(dest))
                if code != 0:
                    raise CheckError(
                        f"{patch.name}: git apply -R failed in {dest}: {err.strip()}"
                    )
                restored += 1
            if whole_set(dest, files) != "off":
                raise CheckError(
                    f"{files[0].name}: {dest} holds neither side of this patch set: "
                    "the checkout moved or something else changed it"
                )
            already = len(files) - restored
        if name is not None and state == "off":
            drop_record(dest, name)
    check = list(files)
    if record:
        check += record_files
    lines = changes_in(dest, check)
    if besides:
        # A stacking tool restores several sets of the same checkout, the
        # later one standing on the files of the earlier: the changes of the
        # sets that still stand are not this restore's leftover.
        lines = [line for line in lines if line.split(" ", 1)[-1] not in besides]
    if lines:
        more = f" (and {len(lines) - 1} more)" if len(lines) > 1 else ""
        raise CheckError(f"{dest}: changes remain after the restore: {lines[0]}{more}")
    if record:
        drop_record(dest, name)
    return restored, already


def status_set(dest, files):
    state = whole_set(dest, files)
    if state == "applied":
        return [(patch.name, "applied") for patch in files]
    if state == "off":
        return [(patch.name, "not applied") for patch in files]
    states = []
    for patch in files:
        if git("apply", "-R", "--check", str(patch), cwd=str(dest))[0] == 0:
            states.append((patch.name, "applied"))
        elif git("apply", "--check", str(patch), cwd=str(dest))[0] == 0:
            states.append((patch.name, "not applied"))
        else:
            states.append((patch.name, "does not match"))
    return states


def load_dirs(contract, patch_dirs):
    """The patch sets of several directories; a source patched twice is refused."""
    sets, problems = {}, []
    for directory in patch_dirs:
        found, found_problems = load_sets(contract, Path(directory))
        problems += found_problems
        for name, files in found.items():
            if name in sets:
                problems.append(
                    f"{name}: patch sets of several modules: one module per source expected"
                )
                continue
            sets[name] = files
    return sets, problems


def all_sets(contract, contract_path):
    """The merged patch sets of every module declared by the contract."""
    declared = modules.load(contract_path)
    if not declared:
        legacy = modules.contract_root(contract_path) / "patches"
        if legacy.is_dir():
            return load_sets(contract, legacy)
        raise projects.ProjectError(
            f"{contract_path}: no modules declared; pass --patches DIR"
        )
    return load_dirs(
        contract,
        [m["patches"] for m in declared.values() if "patches" in m],
    )


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--contract", default=CONTRACT)
    common.add_argument("--patches", default="")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", parents=[common])
    commands.add_parser("list", parents=[common])
    for name in ("apply", "restore", "status"):
        command = commands.add_parser(name, parents=[common])
        where = command.add_mutually_exclusive_group(required=True)
        where.add_argument("--cache")
        where.add_argument("--tree")
        command.add_argument("--source", action="append", default=[])
        if name in ("apply", "restore"):
            command.add_argument("--any-revision", action="store_true")
    args = parser.parse_args(argv)

    try:
        contract = projects.load(args.contract)
        if args.patches:
            sets, problems = load_sets(contract, Path(args.patches))
        else:
            sets, problems = all_sets(contract, args.contract)
    except (projects.ProjectError, modules.ModuleError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    total = sum(len(files) for files in sets.values())
    if args.command == "check":
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        print(
            f"check: {len(sets)} patch set(s), {total} patch(es), {len(contract)} project(s)"
        )
        return 1 if problems else 0
    if problems:
        for problem in problems:
            print(f"FAIL {problem}", file=sys.stderr)
        print("error: the layout is unusable; run check", file=sys.stderr)
        return 2
    if args.command == "list":
        for name in sorted(sets):
            print(f"{name} {contract[name]['commit']}")
            for patch in sets[name]:
                print(f"  {patch.name}")
        return 0

    counts = {}
    try:
        for name in chosen(sets, contract, args.source):
            source = contract[name]
            if args.cache:
                dest = cache_checkout(Path(args.cache), name, source)
            else:
                if not source["path"]:
                    raise projects.ProjectError(
                        f"{name}: the contract gives no path, so it is not in the tree"
                    )
                dest = tree_checkout(
                    Path(args.tree) / source["path"],
                    name,
                    source,
                    getattr(args, "any_revision", False),
                )
            if args.command == "apply":
                require_clean(dest, "apply", sets[name])
                counts[name] = apply_set(dest, sets[name], name)
                print(
                    f"apply: {name}: {counts[name]} patch(es) at {source['commit'][:12]} in {dest}"
                )
            elif args.command == "restore":
                restored, already = restore_set(dest, sets[name], name)
                counts[name] = restored
                print(
                    f"restore: {name}: {restored} restored, {already} already off, in {dest}"
                )
            else:
                for patch, state in status_set(dest, sets[name]):
                    print(f"status: {name}: {patch}: {state}")
    except projects.ProjectError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except CheckError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.command in ("apply", "restore"):
        verb = "applied" if args.command == "apply" else "restored"
        print(f"{verb} {sum(counts.values())} patch(es) on {len(counts)} project(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
