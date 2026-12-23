#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The anchors entries_check.py holds, one per line; the test takes each off a copy."""

import ast
import sys
from pathlib import Path


def marks() -> list[str]:
    """The third constant of every MARKS row."""
    tree = ast.parse(
        Path(__file__).with_name("entries_check.py").read_text(encoding="utf-8")
    )
    rows: list[str] = []
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        target = statement.targets[0]
        if not isinstance(target, ast.Name) or target.id != "MARKS":
            continue
        value = statement.value
        if not isinstance(value, ast.Tuple):
            continue
        for row in value.elts:
            if not isinstance(row, ast.Tuple):
                continue
            mark = row.elts[2]
            if isinstance(mark, ast.Constant) and isinstance(mark.value, str):
                rows.append(mark.value)
    return rows


sys.stdout.write("\n".join(marks()) + "\n")
