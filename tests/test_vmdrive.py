#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The VM driver: an exited qemu is loud instead of a silent wait (L37)."""

import importlib.util
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("vmdrive", ROOT / "image/vmdrive.py")
assert SPEC is not None and SPEC.loader is not None
vmdrive = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vmdrive)


class ReadUntilTest(unittest.TestCase):
    """A qemu that died early must end the wait instead of burning the budget."""

    def test_an_exited_process_stops_the_wait(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "print('boom')"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        started = time.monotonic()
        marker = vmdrive.read_until(proc, ["login:"], time.time() + 5)
        elapsed = time.monotonic() - started
        proc.kill()
        proc.stdin.close()  # type: ignore[union-attr]
        proc.stdout.close()
        self.assertIsNone(marker)
        self.assertLess(elapsed, 2.0, f"the wait ignored EOF for {elapsed:.1f}s")


if __name__ == "__main__":
    unittest.main()
