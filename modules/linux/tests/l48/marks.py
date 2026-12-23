#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The anchors check.py holds, one per line; the test takes each off a copy."""

import ast
import sys
from pathlib import Path

tree = ast.parse(Path(__file__).with_name("check.py").read_text(encoding="utf-8"))
names = [row.elts[2].value for a in tree.body
         if isinstance(a, ast.Assign) and a.targets[0].id == "MARKS"
         for row in a.value.elts]
sys.stdout.write("\n".join(names) + "\n")
