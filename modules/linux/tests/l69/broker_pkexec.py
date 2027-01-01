#!/usr/bin/env python3
"""The fake pc-auth broker of the l69 suite: serves the socket the PAM module of the image
dials, counts and validates every request, runs the command that provokes them (pkexec as
the fixture user) and compares both the command's exit code and the request count.

usage: broker_pkexec.py <socket path> <case> <expected exit: 0 | fail> <requests> <command...>
cases: nominal (approves), not_visible (refuses), hangup (closes without a reply)
Exits 0 on a match, 1 on a mismatch."""

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading

path, case, want, requests = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
command = sys.argv[5:]
if case not in ("nominal", "not_visible", "hangup") or want not in ("0", "fail"):
    raise SystemExit(f"unknown case {case!r} or expectation {want!r}")

with contextlib.suppress(FileNotFoundError):
    os.unlink(path)
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(8)
server.settimeout(0.2)
seen: list[dict] = []
problems: list[str] = []
stop = threading.Event()


def handle(conn):
    line = b""
    while not line.endswith(b"\n"):
        chunk = conn.recv(4096)
        if not chunk:
            break
        line += chunk
    request = json.loads(line.decode())
    nonce = request.get("nonce")
    if request.get("v") != 1:
        problems.append(f"version {request.get('v')!r}")
    if not (isinstance(nonce, str) and len(nonce) == 32):
        problems.append(f"nonce {nonce!r}")
    seen.append(request)
    if case == "hangup":
        return
    reply = {"v": 1, "nonce": nonce, "ok": case == "nominal"}
    if case == "not_visible":
        reply["reason"] = "not_visible"
    conn.sendall((json.dumps(reply) + "\n").encode())


def serve():
    while not stop.is_set():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        except OSError:
            return
        with conn:
            try:
                handle(conn)
            except (ValueError, OSError) as error:
                problems.append(f"request: {error}")


worker = threading.Thread(target=serve, daemon=True)
worker.start()
done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=120)
stop.set()
worker.join(timeout=5)
server.close()
ok = (done.returncode == 0) if want == "0" else (done.returncode != 0)
print(f"l69 broker case {case}: command={done.returncode} requests={len(seen)}")
if not ok:
    print(
        f"l69 broker case {case}: the command exit {done.returncode} does not match {want!r}"
    )
if len(seen) != requests:
    print(f"l69 broker case {case}: {len(seen)} broker requests, {requests} expected")
for problem in problems:
    print(f"l69 broker case {case}: {problem}")
sys.exit(0 if ok and len(seen) == requests and not problems else 1)
