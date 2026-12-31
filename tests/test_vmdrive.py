# SPDX-License-Identifier: Apache-2.0
"""The VM driver: an exited qemu is loud instead of a silent wait (L37)."""

import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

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
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.close()
        proc.stdout.close()
        self.assertIsNone(marker)
        self.assertLess(elapsed, 2.0, f"the wait ignored EOF for {elapsed:.1f}s")


class ReadUntilStreamTest(unittest.TestCase):
    """The serial reader against a plain pipe standing for the qemu tty."""

    def setUp(self) -> None:
        read, self.write = os.pipe()
        self.stream = os.fdopen(read, "rb", buffering=0)
        self.proc = types.SimpleNamespace(stdout=self.stream)
        self.addCleanup(self.stream.close)
        self.addCleanup(os.close, self.write)

    def test_a_marker_split_over_two_reads_is_found(self) -> None:
        chunks = [b"loc", b"alhost:~# "]
        real = os.read

        def one_by_one(fd: int, size: int) -> bytes:
            real(fd, 1)
            return chunks.pop(0)

        os.write(self.write, b"xx")
        with mock.patch.object(vmdrive.os, "read", one_by_one):
            found = vmdrive.read_until(self.proc, vmdrive.PROMPTS, time.time() + 5)
        self.assertEqual(found, "localhost:~#")

    def test_a_silent_console_waits_then_reaches_the_deadline(self) -> None:
        answers: list[tuple[list[object], list[object], list[object]]] = [([], [], [])]

        def quiet(*_args: object) -> tuple[list[object], list[object], list[object]]:
            return answers.pop()

        clock = iter([0.0, 10.0])
        with (
            mock.patch.object(vmdrive.select, "select", quiet),
            mock.patch.object(vmdrive.time, "time", lambda: next(clock)),
        ):
            self.assertIsNone(vmdrive.read_until(self.proc, ["login:"], 5.0))

    def test_a_read_error_counts_as_the_end_of_the_console(self) -> None:
        os.write(self.write, b"x")
        with mock.patch.object(vmdrive.os, "read", side_effect=OSError):
            self.assertIsNone(
                vmdrive.read_until(self.proc, ["login:"], time.time() + 5)
            )
        self.assertIn("qemu exited", vmdrive.transcript)


class MainTest(unittest.TestCase):
    """The driver's session against a stand-in qemu process."""

    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.log = Path(work.name) / "log"
        self.steps = Path(work.name) / "steps.json"
        self.steps.write_text(json.dumps([["true", 5], ["false", 5]]))
        self.proc = mock.Mock()
        self.proc.stdin = io.BytesIO()
        self.proc.poll.return_value = 0
        self.argv = ["vmdrive.py", "k", "i", str(self.log), str(self.steps), "url"]

    def drive(self, answers: list[str | None], argv: list[str] | None = None) -> int:
        with (
            mock.patch.object(vmdrive.sys, "argv", argv or self.argv),
            mock.patch.object(vmdrive.sys, "stderr", io.StringIO()),
            mock.patch.object(vmdrive.subprocess, "Popen", return_value=self.proc),
            mock.patch.object(vmdrive, "read_until", side_effect=answers),
            mock.patch.dict(os.environ, {"VM_SHARE": "/share"}),
        ):
            return int(vmdrive.main())

    def test_every_step_is_typed_then_the_vm_is_powered_off(self) -> None:
        self.assertEqual(self.drive(["login:", "~ #", "~ #", "~ #", "~ #"]), 0)
        self.assertEqual(
            self.proc.stdin.getvalue(), b"root\ntrue\nfalse\npoweroff -f\n"
        )
        self.assertTrue(self.log.is_file())
        self.proc.kill.assert_not_called()

    def test_no_login_prompt_is_a_boot_timeout(self) -> None:
        self.assertEqual(self.drive([None], [*self.argv, "1"]), 2)

    def test_a_stuck_step_stops_the_session(self) -> None:
        self.assertEqual(self.drive(["login:", "~ #", None]), 3)
        self.assertNotIn(b"false", self.proc.stdin.getvalue())

    def test_a_vm_that_ignores_poweroff_is_killed(self) -> None:
        self.proc.wait.side_effect = subprocess.TimeoutExpired("qemu", 120)
        self.proc.poll.return_value = None
        self.assertEqual(self.drive(["login:", "~ #", "~ #", "~ #", "~ #"]), 0)
        self.assertEqual(self.proc.kill.call_count, 2)

    def test_missing_arguments_are_refused(self) -> None:
        self.assertEqual(self.drive([], self.argv[:4]), 1)

    def test_an_empty_modloop_url_is_refused(self) -> None:
        self.assertEqual(self.drive([], [*self.argv[:5], ""]), 1)

    def test_run_as_a_program_exits_with_the_return_code(self) -> None:
        with (
            mock.patch.object(sys, "argv", ["vmdrive.py"]),
            mock.patch.object(sys, "stderr", io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            runpy.run_path(str(ROOT / "image/vmdrive.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 1)
