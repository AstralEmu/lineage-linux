#!/usr/bin/env python3
"""One case of the l67 module suite: the fake broker of one connection, the compiled
module driven through it, the return compared to the expectation. Exits 0 on a match,
1 on a mismatch. Nothing here can outlive the module's reply timeout of 35 seconds.

usage: broker_once.py <pam_test binary> <socket path> <case> <expected> [tty]"""

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading

binary, path, case, want = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
tty = sys.argv[5] if len(sys.argv) > 5 else None

with contextlib.suppress(FileNotFoundError):
    os.unlink(path)

server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(1)
holder: dict = {}


def broker():
    conn, _ = server.accept()
    line = b""
    while not line.endswith(b"\n"):
        chunk = conn.recv(4096)
        if not chunk:
            break
        line += chunk
    holder["request"] = line.decode()
    if case == "local_peer":
        # The module refused this server before saying anything: nothing was disclosed.
        conn.close()
        server.close()
        return
    nonce = json.loads(line.decode())["nonce"]
    if case == "nominal":
        reply = json.dumps({"v": 1, "nonce": nonce, "ok": True})
    elif case in ("not_visible", "no_lock_screen", "rate_limited", "timeout"):
        reply = json.dumps({"v": 1, "nonce": nonce, "ok": False, "reason": case})
    elif case == "mismatch":
        reply = json.dumps(
            {
                "v": 1,
                "nonce": "".join("e" if c == "f" else "f" for c in nonce),
                "ok": True,
            }
        )
    elif case == "broken":
        reply = "not json"
    elif case == "hangup":
        conn.close()
        server.close()
        return
    conn.sendall((reply + "\n").encode())
    conn.close()
    server.close()


worker = threading.Thread(target=broker)
worker.daemon = True
worker.start()
env = dict(os.environ)
env.pop("L67_TTY", None)
if tty:
    env["L67_TTY"] = tty
module = subprocess.run(
    [binary, "socket=" + path],
    check=False,
    env=env,
    capture_output=True,
    text=True,
    timeout=120,
)
worker.join(timeout=60)
print(f"l67 module case {case}: module={module.returncode}")
if case == "local_peer" and holder.get("request") != "":
    print(
        f"l67 module case {case}: the module sent {holder.get('request')!r} to a local server"
    )
    sys.exit(1)
sys.exit(0 if module.returncode == want else 1)
