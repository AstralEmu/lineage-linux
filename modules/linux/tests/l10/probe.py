#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""L10: the container's sound, end to end, through the compositor's pipes.

A private session, with no sound card: one D-Bus daemon, one PipeWire that loads the
fragment pc-containerd writes, WirePlumber and pipewire-pulse. A container has no card
it may open (/dev/snd is 0660 system:audio and Android's audio server holds it), so the
copy of the distribution's pipewire.conf used here carries no ALSA factory either: the
compositor's pipes are then the only sink and the only source, as they are in a
container.

Checks, in order:
  1. the fragment makes <name>.out the default sink and <name>.in the default source;
  2. the sink's sample specification is the one the contract names;
  3. a tone played through the default sink (paplay, what a game does) arrives in
     <name>.out with its pitch and its length;
  4. a mono tone written into <name>.in comes back from the default source (parec)
     with its pitch.
Exit 0 and "audio probe: ok" only when every check holds.
"""

import argparse
import fcntl
import math
import os
import select
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time

TOOLS = (
    "dbus-daemon",
    "pipewire",
    "wireplumber",
    "pipewire-pulse",
    "pactl",
    "paplay",
    "parec",
)
DISTRO_CONF = "/usr/share/pipewire/pipewire.conf"
PIPE_BYTES = 16384  # what AudioOut asks of its pipe (F_SETPIPE_SZ)
F_SETPIPE_SZ = 1031
WINDOW = 4096
SETTLE = 0.3


def fail(message):
    print("FAIL: " + message)
    raise SystemExit(1)


def need(command):
    path = shutil.which(command)
    if path is None:
        fail(command + " is not installed here (use tests/Containerfile.l10)")
    return path


def wait_for(path, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if os.path.exists(path):
            return True
        time.sleep(0.05)
    return False


def tone(rate, channels, hz, seconds, amplitude):
    frames = int(rate * seconds)
    return b"".join(
        struct.pack("<h", int(amplitude * math.sin(2 * math.pi * hz * i / rate)))
        * channels
        for i in range(frames)
    )


def write_wav(path, pcm, rate, channels):
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        rate,
        rate * channels * 2,
        channels * 2,
        16,
        b"data",
        len(pcm),
    )
    with open(path, "wb") as stream:
        stream.write(header)
        stream.write(pcm)


def loudest(samples):
    best, at = -1.0, 0
    for start in range(0, max(1, len(samples) - WINDOW + 1), WINDOW // 2):
        window = samples[start : start + WINDOW]
        energy = sum(value * value for value in window)
        if energy > best:
            best, at = energy, start
    return at, best


def peak_hz(samples, rate, low, high, step=2.0):
    """Frequency of the strongest component of the loudest window, by Goertzel."""
    at, _ = loudest(samples)
    window = samples[at : at + WINDOW]
    if len(window) < WINDOW:
        return 0.0
    window = [
        value * (0.5 - 0.5 * math.cos(2 * math.pi * i / WINDOW))
        for i, value in enumerate(window)
    ]
    best, frequency = -1.0, 0.0
    candidate = low
    while candidate <= high:
        coefficient = 2 * math.cos(2 * math.pi * candidate / rate)
        first = second = 0.0
        for value in window:
            first, second = value + coefficient * first - second, first
        power = first * first + second * second - coefficient * first * second
        if power > best:
            best, frequency = power, candidate
        candidate += step
    return frequency


class Session:
    """dbus-daemon, pipewire, wireplumber, pipewire-pulse, in one private runtime dir."""

    def __init__(self, work):
        self.work = work
        self.run_dir = os.path.join(work, "run")
        self.config = os.path.join(work, "config")
        self.bus = os.path.join(work, "bus")
        self.env = dict(
            os.environ,
            XDG_RUNTIME_DIR=self.run_dir,
            PIPEWIRE_RUNTIME_DIR=self.run_dir,
            DBUS_SESSION_BUS_ADDRESS="unix:path=" + self.bus,
        )
        self.daemon_env = dict(
            self.env, PIPEWIRE_CONFIG_DIR=self.config, PIPEWIRE_LOG_LEVEL="2"
        )
        self.processes = []

    def start(self, argv, log, env):
        # The descriptor lives in the child once Popen has forked: closed here right after.
        descriptor = os.open(
            os.path.join(self.work, log), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644
        )
        try:
            process = subprocess.Popen(
                argv,
                env=env,
                stdout=descriptor,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            os.close(descriptor)
        self.processes.append(process)
        return process

    def up(self):
        if os.path.isdir(self.run_dir):
            shutil.rmtree(self.run_dir)
        os.makedirs(self.run_dir, mode=0o700)
        os.makedirs(os.path.join(self.config, "pipewire.conf.d"), exist_ok=True)
        if not os.path.isfile(DISTRO_CONF):
            fail(DISTRO_CONF + " is missing: PipeWire's package is not installed here")
        with open(DISTRO_CONF, encoding="utf-8") as stream:
            lines = stream.read().splitlines(keepends=True)
        # No sound card for the container's uids: no ALSA factory (see the module docstring).
        with open(
            os.path.join(self.config, "pipewire.conf"), "w", encoding="utf-8"
        ) as out:
            out.writelines(line for line in lines if "api.alsa" not in line)
        self.start(
            [
                need("dbus-daemon"),
                "--session",
                "--address=unix:path=" + self.bus,
                "--nofork",
                "--print-pid",
            ],
            "dbus.log",
            self.env,
        )
        if not wait_for(self.bus, 10):
            fail("the session bus did not come up")
        self.start([need("pipewire")], "pipewire.log", self.daemon_env)
        if not wait_for(os.path.join(self.run_dir, "pipewire-0"), 10):
            fail("PipeWire did not come up")
        self.start([need("wireplumber")], "wireplumber.log", self.env)
        self.start([need("pipewire-pulse")], "pulse.log", self.env)
        if not wait_for(os.path.join(self.run_dir, "pulse", "native"), 20):
            fail("pipewire-pulse did not come up")

    def down(self):
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)

    def run(self, argv, timeout=20):
        return subprocess.run(
            argv,
            check=False,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )


def default_of(session, which):
    answer = session.run([need("pactl"), "info"])
    for line in answer.stdout.splitlines():
        if line.startswith(which + ":"):
            return line.split(":", 1)[1].strip()
    return ""


def sample_spec(session, sink):
    answer = session.run([need("pactl"), "list", "sinks"])
    inside = False
    for line in answer.stdout.splitlines():
        if line.startswith("\tName: "):
            inside = line.split(": ", 1)[1].strip() == sink
        elif inside and "Sample Specification:" in line:
            return line.split(":", 1)[1].strip()
    return ""


def read_pipe(path, stop, chunks):
    descriptor = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    fcntl.fcntl(descriptor, F_SETPIPE_SZ, PIPE_BYTES)
    while not stop.is_set():
        try:
            chunk = os.read(descriptor, 65536)
        except BlockingIOError:
            chunk = b""
        if chunk:
            chunks.append(chunk)
        else:
            time.sleep(0.005)
    try:
        chunks.append(os.read(descriptor, 65536))
    except BlockingIOError:
        pass
    os.close(descriptor)


def check_sink(session, args, work):
    rate = int(args.rate)
    tone_hz = 440
    frames = int(rate * 0.4)
    wav = os.path.join(work, "tone.wav")
    write_wav(
        wav,
        tone(rate, int(args.channels), tone_hz, 0.4, 8000),
        rate,
        int(args.channels),
    )
    pipe = os.path.join(args.audio, args.name + args.out)
    stop, chunks = threading.Event(), []
    reader = threading.Thread(target=read_pipe, args=(pipe, stop, chunks))
    reader.start()
    try:
        answer = session.run([need("paplay"), wav])
    finally:
        time.sleep(SETTLE)
        stop.set()
        reader.join()
    if answer.returncode != 0:
        fail(
            "paplay could not play into the default sink: "
            + answer.stderr.strip()[:200]
        )
    data = b"".join(chunks)
    count = len(data) // 2
    interleaved = struct.unpack(f"<{count}h", data[: count * 2])
    channels = int(args.channels)
    # One channel: the interleaved stream runs at channels times the sample rate.
    samples = interleaved[::channels]
    if not samples:
        fail("no PCM reached " + pipe)
    if len(samples) < frames * 9 // 10:
        fail(f"{pipe} carried {len(samples)} frames, the tone was {frames}")
    amplitude = max(abs(value) for value in samples)
    if amplitude < 1000:
        fail(f"{pipe} is silent (peak {amplitude})")
    found = peak_hz(samples, rate, 200, 800)
    if abs(found - tone_hz) > 8:
        fail(f"{pipe} carries a tone at {found:.0f} Hz, not {tone_hz}")
    print(f"sink: {len(samples)} frames, {found:.0f} Hz, peak {amplitude}")


def check_source(session, args, work):
    rate = int(args.rate)
    mic_hz = 400
    pipe = os.path.join(args.audio, args.name + args.in_suffix)
    # The source reads the pipe only while a stream captures, and PipeWire drops what waits
    # in it before that: the tone goes in once parec runs, in 10 ms chunks (under PIPE_BUF, so
    # a pipe select() calls writable takes one whole). parec's stdout is read as it comes:
    # a file left open at SIGTERM would lose what it still buffers.
    descriptor = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
    piece = tone(rate, int(args.mic_channels), mic_hz, 0.01, 6000)
    poller = select.poll()
    poller.register(descriptor, select.POLLOUT)
    captured = []
    recorder = subprocess.Popen(
        [
            need("parec"),
            "--device=" + args.source,
            "--format=s16le",
            "--rate=" + args.rate,
            "--channels=1",
            "--raw",
        ],
        env=session.env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    reader = threading.Thread(
        target=lambda: captured.extend(iter(lambda: recorder.stdout.read(4096), b""))
    )
    reader.start()
    try:
        time.sleep(SETTLE)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if poller.poll(500):
                os.write(descriptor, piece)
    finally:
        os.killpg(recorder.pid, signal.SIGTERM)
        recorder.wait(timeout=5)
        reader.join(timeout=5)
        os.close(descriptor)
    count = sum(len(chunk) for chunk in captured) // 2
    samples = struct.unpack(f"<{count}h", b"".join(captured)[: count * 2])
    amplitude = max((abs(value) for value in samples), default=0)
    if amplitude < 500:
        fail(f"nothing audible was recorded from {args.source} (peak {amplitude})")
    found = peak_hz(samples, rate, 200, 800)
    if abs(found - mic_hz) > 8:
        fail(f"the microphone carries a tone at {found:.0f} Hz, not {mic_hz}")
    print(f"source: {len(samples)} frames, {found:.0f} Hz, peak {amplitude}")


def main():
    parser = argparse.ArgumentParser(description="container sound through the pipes")
    parser.add_argument(
        "--work", required=True, help="scratch directory of the session"
    )
    parser.add_argument("--audio", required=True, help="the compositor's audio folder")
    parser.add_argument(
        "--fragment", required=True, help="the daemon's PipeWire fragment"
    )
    parser.add_argument("--name", required=True, help="the container's name")
    parser.add_argument("--out", required=True)
    parser.add_argument("--in-suffix", required=True, dest="in_suffix")
    parser.add_argument("--sink", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sample-spec", required=True, dest="spec")
    parser.add_argument("--rate", required=True)
    parser.add_argument("--channels", required=True)
    parser.add_argument("--mic-channels", required=True, dest="mic_channels")
    args = parser.parse_args()
    for tool in TOOLS:
        need(tool)
    session = Session(args.work)
    # PipeWire reads pipewire.conf.d at start only: the fragment is in place before it runs.
    os.makedirs(os.path.join(session.config, "pipewire.conf.d"), exist_ok=True)
    shutil.copyfile(
        args.fragment,
        os.path.join(session.config, "pipewire.conf.d", "pc-android.conf"),
    )
    try:
        session.up()
        # WirePlumber names the default once the nodes exist: it may lag the socket.
        deadline = time.monotonic() + 15
        while True:
            sink = default_of(session, "Default Sink")
            source = default_of(session, "Default Source")
            if "@" not in sink or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        if sink != args.sink:
            fail("the default sink is " + (sink or "none") + ", not " + args.sink)
        if source != args.source:
            fail("the default source is " + (source or "none") + ", not " + args.source)
        spec = sample_spec(session, args.sink)
        if spec != args.spec:
            fail(
                "the sink's sample specification is " + (spec or "none") + ", the "
                "contract says " + args.spec
            )
        check_sink(session, args, args.work)
        check_source(session, args, args.work)
    finally:
        session.down()
    print("audio probe: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
