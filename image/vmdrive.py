#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Drives a qemu -nographic VM over its serial console: boots Alpine's netboot system, runs the
# steps of the image build inside it and answers with the transcript. The steps are shell lines
# sent on the tty; a step is done when the root prompt returns. qemu runs a real aarch64 kernel,
# so the aarch64 post-install scripts of the packages are executed natively: no host binfmt.
import json
import os
import select
import subprocess
import sys
import time

PROMPTS = ["localhost:~#", "~ #"]
transcript = ""


def read_until(proc, markers, deadline):
    global transcript
    tail = ""
    while time.time() < deadline:
        r, _, _ = select.select([proc.stdout], [], [], 2.0)
        if not r:
            continue
        try:
            chunk = os.read(proc.stdout.fileno(), 65536)
        except OSError:
            chunk = b""
        if not chunk:
            # An empty read is EOF: qemu is gone, no marker will come.
            transcript += "\nqemu exited before any marker\n"
            return None
        t = chunk.decode("utf-8", "replace")
        transcript += t
        tail += t
        for m in markers:
            if m in tail:
                return m
    return None


def main():
    a = sys.argv
    if len(a) < 6:
        sys.stderr.write(
            "usage: vmdrive.py <kernel> <initrd> <log> <steps.json>"
            " [modloop-url] [boot-timeout-s]\n"
        )
        return 1
    kernel, initrd, log_path, steps_path = a[1], a[2], a[3], a[4]
    modloop = a[5] if len(a) > 5 else None
    boot_timeout = int(a[6]) if len(a) > 6 else 420
    with open(steps_path, encoding="utf-8") as f:
        steps = json.load(f)
    alpine_repo = os.environ.get(
        "ALPINE_REPO", "http://dl-cdn.alpinelinux.org/alpine/v3.25/main/"
    )
    if not modloop:
        sys.stderr.write("no modloop url: the kernel would fetch it from upstream\n")
        return 1
    append = (
        "console=ttyAMA0 ip=dhcp alpine_repo=" + alpine_repo + " modloop=" + modloop
    )
    cmd = [
        "qemu-system-aarch64",
        "-M",
        "virt",
        "-cpu",
        "max",
        "-smp",
        "4",
        "-m",
        "4096",
        "-nographic",
        "-kernel",
        kernel,
        "-initrd",
        initrd,
        "-append",
        append,
        "-device",
        "virtio-9p-pci,fsdev=hostshare,mount_tag=hostshare",
        "-fsdev",
        "local,id=hostshare,path=" + os.environ["VM_SHARE"] + ",security_model=none",
        "-nic",
        "user,model=virtio-net-pci",
    ]
    sys.stderr.write("starting: " + " ".join(cmd) + "\n")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    rc = 0
    try:
        if read_until(proc, ["login:"], time.time() + boot_timeout) is None:
            sys.stderr.write("TIMEOUT: no login prompt\n")
            rc = 2
        else:
            proc.stdin.write(b"root\n")
            proc.stdin.flush()
            read_until(proc, PROMPTS, time.time() + 120)
            first = True
            for i, (c, tmo) in enumerate(steps, 1):
                if not first:
                    read_until(proc, PROMPTS, time.time() + 30)
                first = False
                proc.stdin.write((c + "\n").encode())
                proc.stdin.flush()
                if read_until(proc, PROMPTS, time.time() + tmo) is None:
                    sys.stderr.write(f"TIMEOUT on step {i}: {c}\n")
                    rc = 3
                    break
            proc.stdin.write(b"poweroff -f\n")
            proc.stdin.flush()
            try:
                proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
    finally:
        if proc.poll() is None:
            proc.kill()
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(transcript)
    if rc:
        # A CI transcript dies with the runner temp dir: the job log carries the
        # tail, the only console evidence for a timeout there.
        sys.stderr.write("VM transcript tail:\n" + transcript[-6000:])
    sys.stderr.write(f"qemu done rc: {rc} transcript: {log_path}\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
