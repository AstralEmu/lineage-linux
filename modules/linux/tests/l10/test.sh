#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L10: the container's sound reaches Android through the compositor's pipes.
#
# The pinned PcTerminal daemon makes a pair of FIFOs per container and writes a PipeWire
# fragment that turns them into the container's default sink and source; the pinned
# PcWayland compositor plays and records them on AudioTrack and AudioRecord. This test
# takes the fragment out of the pin, runs it in a private PipeWire, WirePlumber and
# pipewire-pulse session with no sound card (a container has none it may open), and judges
# that session end to end: the default sink and source, the sink's sample specification,
# a tone played through the default sink arriving in <name>.out, and a mono tone written
# into <name>.in coming back from the default source.
#
# Then the red runs: a fragment at half the rate, a fragment with no audio modules, and a
# fragment whose microphone reads the playback pipe. Each must fail, on its own check.
#
# The host toolchain is used when it has PipeWire and its clients; otherwise the
# container of modules/linux/tests/Containerfile.l10 runs the same probe.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l10-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# The contract's audio-pipes values and the PcTerminal pin (contract/interfaces.json):
# nothing below is written twice.
read -r url commit guest dir out in_suffix sink source format rate stereo mono \
    < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
pin = data["sources"]["PcTerminal"]
values = next(i["values"] for i in data["interfaces"] if i["id"] == "audio-pipes")
print(pin["url"], pin["commit"], values["guest"], values["dir"], values["out"],
      values["in"], values["sink"], values["source"], values["format"], values["rate"],
      values["stereo"], values["mono"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die "the contract has no PcTerminal pin"

cache=${L10_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l10}/PcTerminal
if [ ! -d "$cache/.git" ]; then
    mkdir -p "$cache"
    git -C "$cache" init -q
    git -C "$cache" fetch -q --depth 1 "$url" "$commit"
    git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"

# The daemon's own fragment, written the way build_audio_conf writes it, and the two
# pipes it names (0666, made before PipeWire starts: containerd/src/audio.c).
name=debian-trixie
audio=$work/audio
mkdir -p "$audio" "$work/fragment"
mkfifo -m 666 "$audio/$name$out" "$audio/$name$in_suffix"
python3 "$root/modules/linux/tests/l10/audio-fragment.py" "$cache/containerd/src/session.c" "$name" \
    "$guest/$dir" "$work/fragment/pc-android.conf"
grep -Fq "$guest/$dir/$name$out" "$work/fragment/pc-android.conf" \
    || die "the fragment does not name the container's playback pipe"
# A container sees the folder at $guest/$dir; here it is $audio, so the same fragment is
# written once more with the path this host can reach (nothing else differs).
mkdir -p "$work/runtime"
python3 "$root/modules/linux/tests/l10/audio-fragment.py" "$cache/containerd/src/session.c" "$name" \
    "$audio" "$work/runtime/pc-android.conf"
fragment=$work/runtime/pc-android.conf
spec="${format,,} ${stereo}ch ${rate}Hz"
other_rate=$((rate / 2))

probe() { # <fragment> <audio dir> <name> <session scratch>
    python3 "$root/modules/linux/tests/l10/probe.py" --work "$4" --audio "$2" --fragment "$1" \
        --name "$3" --out "$out" --in-suffix "$in_suffix" --sink "$sink" \
        --source "$source" --sample-spec "$spec" --rate "$rate" --channels "$stereo" \
        --mic-channels "$mono"
}

# PipeWire and its clients, or the container that has them.
missing=
for tool in dbus-daemon pipewire wireplumber pipewire-pulse pactl paplay parec; do
    command -v "$tool" >/dev/null || missing=$tool
done
if [ -n "$missing" ] || [ ! -f /usr/share/pipewire/pipewire.conf ]; then
    command -v podman >/dev/null \
        || die "no PipeWire session here ($missing) and no podman for modules/linux/tests/Containerfile.l10"
    image=localhost/lineage-linux-l10-test
    podman build -q --build-arg "IMAGE=${L10_IMAGE:-docker.io/library/debian:stable-slim}" \
        -t "$image" -f "$root/modules/linux/tests/Containerfile.l10" "$root/modules/linux/tests" >/dev/null
    probe() {
        podman run --rm --network none -v "$work:$work:z" \
            -v "$root/modules/linux/tests/l10:$root/modules/linux/tests/l10:ro,z" "$image" \
            python3 "$root/modules/linux/tests/l10/probe.py" --work "$4" --audio "$2" --fragment "$1" \
            --name "$3" --out "$out" --in-suffix "$in_suffix" --sink "$sink" \
            --source "$source" --sample-spec "$spec" --rate "$rate" --channels "$stereo" \
            --mic-channels "$mono"
    }
fi

green=$(probe "$fragment" "$audio" "$name" "$work/run-green") \
    || die "the daemon's fragment does not give the container sound: $green"
grep -Fq 'audio probe: ok' <<< "$green" || die "the probe reached no verdict: $green"
printf '%s\n' "$green"

# Red 1: half the rate in the fragment. The sink exists, but it is not the contract's.
mkdir -p "$work/red-rate"
sed "s|^\( *audio\.rate = \).*|\1$other_rate|" "$fragment" \
    > "$work/red-rate/pc-android.conf"
grep -Fq "audio.rate = $other_rate" "$work/red-rate/pc-android.conf" \
    || die "the red fragment was not written"
if red=$(probe "$work/red-rate/pc-android.conf" "$audio" "$name" "$work/run-red-rate"); then
    die "the probe passed with another rate in the fragment: it does not bite ($red)"
fi
grep -Fq 'sample specification' <<< "$red" || die "the rate red failed on another check: $red"

# Red 2: no audio modules at all (an empty fragment). Nothing is the default any more.
mkdir -p "$work/red-none"
: > "$work/red-none/pc-android.conf"
if red=$(probe "$work/red-none/pc-android.conf" "$audio" "$name" "$work/run-red-none"); then
    die "the probe passed without the fragment: it does not bite ($red)"
fi
grep -Fq 'the default sink is' <<< "$red" || die "the empty red failed on another check: $red"

# Red 3: the microphone reads the playback pipe. The tone the probe writes into <name>.in
# is then never recorded; parec hears the played one instead.
mkdir -p "$work/red-mic"
sed "s|$name$in_suffix\"|$name$out\"|" "$fragment" \
    > "$work/red-mic/pc-android.conf"
grep -Fq "pipe.filename = \"$audio/$name$out\"" "$work/red-mic/pc-android.conf" \
    || die "the microphone red fragment was not written"
if red=$(probe "$work/red-mic/pc-android.conf" "$audio" "$name" "$work/run-red-mic"); then
    die "the probe passed with the microphone on the playback pipe: it does not bite ($red)"
fi
# With the source on the playback pipe, nothing the probe writes into <name>.in is ever
# recorded: parec hears silence (the played tone is not replayed here).
grep -Fq "nothing audible was recorded from $source" <<< "$red" \
    || die "the microphone red failed on another check: $red"

echo "l10 tests passed"
