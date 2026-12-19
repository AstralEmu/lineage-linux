#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Remove the old standalone home of the runner when it is safe to do so.

The standalone ROM build used to keep its own home next to the runner's
workspace; it now shares the Astraloid home (warm tree, out and ccache). The old
default home is removed only when it is not the active home, not an Astraloid or
other home, and holds nothing beyond the partial tree of the cancelled first
sync (tree/ and an empty home/). Its size is logged before the removal.

  cleanup_home.py <old home> <active home>
"""

import shutil
import subprocess
import sys
from pathlib import Path

ALLOWED = {"tree", "home"}
OLD_NAME = "lineage-linux"


def keep_reason(old, active):
    """Why old must be kept, or the empty string when it can be removed."""
    if old == active:
        return "it is the active home"
    if old == Path("/") or old in active.parents or active in old.parents:
        return "it overlaps the active home"
    if old.name != OLD_NAME:
        return f"it is not the old standalone home ({OLD_NAME})"
    return ""


def contents_reason(old):
    """Why old is not just the abandoned partial standalone tree."""
    if not old.is_dir() or old.is_symlink():
        return "it is not a directory"
    extra = sorted({entry.name for entry in old.iterdir()} - ALLOWED)
    if extra:
        return "unexpected entries: " + ", ".join(extra)
    home = old / "home"
    if home.exists() and (not home.is_dir() or any(home.iterdir())):
        return "home/ is not an empty directory"
    return ""


def size_of(path):
    """du -sh of path, or a note when du is missing or fails."""
    try:
        done = subprocess.run(
            ["du", "-sh", "--", str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return "unknown (du is unavailable)"
    if done.returncode != 0 or not done.stdout.strip():
        return "unknown (du failed)"
    return done.stdout.split()[0]


def clean(old, active, out=print):
    old, active = Path(old), Path(active)
    if not old.exists() and not old.is_symlink():
        out(f"{old}: absent")
        return
    reason = keep_reason(old, active) or contents_reason(old)
    if reason:
        out(f"{old}: kept: {reason}")
        return
    out(f"{old}: {size_of(old)}")
    shutil.rmtree(old)
    out(f"{old}: removed")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: cleanup_home.py <old home> <active home>", file=sys.stderr)
        return 2
    clean(args[0], args[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
