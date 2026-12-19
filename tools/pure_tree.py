#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Restore a shared Astraloid tree to pure LineageOS before a standalone build.

The standalone ROM reuses Astraloid's warm home (tree, out and ccache). To build
pure LineageOS on that tree without the Astraloid overlay:
- every project repo knows whose worktree carries local changes or untracked
  files is reset to HEAD and cleaned (Astraloid patches the recovery, launcher,
  settings, setup wizard, vendor/lineage, framework, LatinIME, sepolicy, vold
  and updater in place, and some patches create untracked files);
- vendor/extra (Astraloid's overlay, copied by its apply_overlay) is removed;
- the Astraloid local manifest .repo/local_manifests/astraloid.xml and the
  synced-manifest record .repo/astraloid-synced.xml are removed.
The projects come from .repo/project.list (written by repo), falling back to
`repo list`; tools/integrate.py apply then writes this repository's stack.

  pure_tree.py <tree>
"""

import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

EXTRA = Path("vendor/extra")
LOCAL = Path(".repo/local_manifests/astraloid.xml")
SYNCED = Path(".repo/astraloid-synced.xml")
PROJECT_LIST = Path(".repo/project.list")
WORKERS = 8


class PureTreeError(Exception):
    """The tree cannot be restored to pure upstream sources."""


def project_dir(tree, path):
    """The worktree of a project path, refused when it escapes the tree."""
    if path.startswith("/") or ".." in Path(path).parts:
        raise PureTreeError(f"{path}: a project path escapes the tree")
    return tree / path


def project_paths(tree):
    """The project worktree paths of the tree, relative to it."""
    listed = tree / PROJECT_LIST
    if listed.is_file():
        lines = listed.read_text(encoding="utf-8").splitlines()
        return [line.strip() for line in lines if line.strip()]
    if not (tree / ".repo").is_dir():
        return []
    done = subprocess.run(
        ["repo", "list", "-p"],
        cwd=str(tree),
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = done.stderr.strip() or done.stdout.strip()
        raise PureTreeError(f"repo list in {tree}: {detail}")
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def git(project, *args):
    """Run git in one project; a failure stops the restore."""
    done = subprocess.run(
        ["git", "-C", str(project), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = done.stderr.strip() or done.stdout.strip()
        raise PureTreeError(f"git {' '.join(args)} in {project}: {detail}")


def dirty_files(project):
    """The git status lines of one project, or None when it has no checkout."""
    if not (project / ".git").exists():
        return None
    done = subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain"],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = done.stderr.strip() or done.stdout.strip()
        raise PureTreeError(f"git status in {project}: {detail}")
    return [line for line in done.stdout.splitlines() if line.strip()]


def restore_project(project):
    """Reset one project to HEAD and remove its untracked files; True if dirty."""
    changed = dirty_files(project)
    if not changed:
        return False
    git(project, "reset", "-q", "--hard", "HEAD")
    git(project, "clean", "-q", "-fd")
    return True


def restore(tree):
    """Restore every dirty project of the tree; return the restored worktrees."""
    paths = project_paths(tree)
    projects = [project_dir(tree, path) for path in paths]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        states = list(pool.map(restore_project, projects))
    return [project for project, dirty in zip(projects, states) if dirty]


def remove(tree, relative, removed):
    """Remove one Astraloid path; refuse a git project in place of the overlay."""
    path = tree / relative
    if path.is_symlink() or path.is_file():
        path.unlink()
        removed.append(relative)
    elif path.is_dir():
        if (path / ".git").exists():
            raise PureTreeError(f"{relative}: a git project, not an Astraloid overlay")
        shutil.rmtree(path)
        removed.append(relative)


def run(tree, out=print):
    """Restore the tree; return the restored projects and the removed paths."""
    tree = Path(tree)
    if not (tree / ".repo").is_dir():
        raise PureTreeError(f"{tree}: not a synced tree (no .repo)")
    restored = restore(tree)
    for project in restored:
        out(f"pure_tree: restored {project.relative_to(tree)}")
    removed = []
    for relative in (EXTRA, LOCAL, SYNCED):
        remove(tree, relative, removed)
    for relative in removed:
        out(f"pure_tree: removed {relative}")
    if not restored and not removed:
        out("pure_tree: tree already pure")
    return restored, removed


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: pure_tree.py <tree>", file=sys.stderr)
        return 2
    try:
        run(Path(args[0]))
    except PureTreeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
