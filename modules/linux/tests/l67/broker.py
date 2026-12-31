#!/usr/bin/env python3
"""The fake pc-auth broker of the l67 suite: verifies the request one line at a time
(v, a fresh 32-hex nonce, a tty), then replies the line the case asks for and hangs up."""

import contextlib
import json
import os
import socket
import sys

path, case = sys.argv[1], sys.argv[2]
with contextlib.suppress(FileNotFoundError):
    os.unlink(path)
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(1)
conn, _ = server.accept()
line = conn.makefile().readline()
assert line.endswith("\n"), "the request is not newline ended"
req = json.loads(line)
assert req.get("v") == 1, f"version {req.get('v')!r}"
nonce = req.get("nonce")
assert isinstance(nonce, str) and len(nonce) == 32, f"nonce {nonce!r}"
assert all(c in "0123456789abcdef" for c in nonce), f"nonce {nonce!r} is not hex"
tty = req.get("tty")
assert isinstance(tty, str) and tty, f"tty {tty!r}"
want_tty = os.environ.get("L67_EXPECT_TTY")
if want_tty:
    assert tty == want_tty, f"tty {tty!r} instead of {want_tty!r}"
if case == "nominal":
    reply = json.dumps({"v": 1, "nonce": nonce, "ok": True})
elif case in ("not_visible", "no_lock_screen", "rate_limited", "timeout"):
    reply = json.dumps({"v": 1, "nonce": nonce, "ok": False, "reason": case})
elif case == "mismatch":
    other = "".join("e" if c == "f" else "f" for c in nonce)
    reply = json.dumps({"v": 1, "nonce": other, "ok": True})
elif case == "broken":
    reply = "not json"
elif case == "hangup":
    conn.close()
    sys.exit(0)
else:
    raise AssertionError(f"unknown case {case}")
conn.sendall((reply + "\n").encode())
