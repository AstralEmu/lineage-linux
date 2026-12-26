#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Runs the L2 zero-copy probe on the console: builds the chroot producer inside an
# arm64 distribution rootfs, builds and pushes the Android probe, displays the
# chroot's buffer on a SurfaceFlinger layer, captures the default display and
# checks the pixels. The console is the only place that can prove the buffer path.
#
# usage: run-device.sh [--clean]
# Environment:
#   ANDROID_SERIAL  adb device (set it when several are attached)
#   L2_DEVICE_DIR   plain name under /data/local/tmp (default lineage-linux-l2)
#   L2_IMAGE        arm64 rootfs image (default docker.io/library/debian:stable-slim)
#   L2_DNS          DNS server for the rootfs (default: read from the device network)
#   L2_HOLD         seconds the layer stays on screen (default 20)
#   L2_MODES        modes to run (default "ahb export import")
#   L2_OUT          host output directory (default ~/.cache/lineage-linux/l2/out)
#   TREE            synced tree used to build the Android probe (see consumer/build.sh)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dir_name=${L2_DEVICE_DIR:-lineage-linux-l2}
image=${L2_IMAGE:-docker.io/library/debian:stable-slim}
hold=${L2_HOLD:-20}
modes=${L2_MODES:-ahb export import}
out=${L2_OUT:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l2/out}
adb=(adb)
[ -n "${ANDROID_SERIAL:-}" ] && adb=(adb -s "$ANDROID_SERIAL")
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[[ $dir_name =~ ^[A-Za-z0-9_.-]+$ ]] || die "L2_DEVICE_DIR must be a plain directory name"
dir=/data/local/tmp/$dir_name
rootfs=$dir/rootfs

if [ "${1:-}" = --clean ]; then
    "${adb[@]}" shell "rm -rf '$dir'"
    exit 0
fi
[ $# = 0 ] || die "usage: run-device.sh [--clean]"

"${adb[@]}" root >/dev/null
"${adb[@]}" wait-for-device
[ "$("${adb[@]}" shell id -u)" = 0 ] || die "adb cannot run as root on this device"
[ "$("${adb[@]}" shell uname -m)" = aarch64 ] || die "the device is not arm64"
"${adb[@]}" shell test -c /dev/kgsl-3d0 || die "no /dev/kgsl-3d0: not a KGSL device"
mkdir -p "$out"

# Setup inside the rootfs goes through the probe's own chroot launcher: toybox
# mount cannot make / private, which is what keeps the binds out of init.
in_chroot() {
    "${adb[@]}" shell "cd '$dir' && CLASSPATH='$dir/l2probe.jar' app_process \
        -Dl2.lib='$dir/libl2probe.so' '$dir' L2Probe --mode=run --rootfs='$rootfs' -- $*"
}

# Android probe: built with the synced tree tools and pushed first, because the
# rootfs setup below runs through its chroot launcher.
printf 'setup: building the Android probe\n'
bash "$here/consumer/build.sh" "$out/android"
"${adb[@]}" shell "mkdir -p '$dir'"
"${adb[@]}" push "$out/android/libl2probe.so" "$out/android/l2probe.jar" "$dir/" >/dev/null

# The producer runs inside the distribution rootfs; the Android probe starts it
# with chroot(2) in a private mount namespace, so this setup is all it needs.
if ! "${adb[@]}" shell test -f "$dir/rootfs.ready"; then
    printf 'setup: exporting %s\n' "$image"
    container=$(podman create --arch arm64 "$image")
    podman export -o "$out/rootfs.tar" "$container"
    podman rm "$container" >/dev/null
    "${adb[@]}" push "$out/rootfs.tar" "$dir/rootfs.tar" >/dev/null
    "${adb[@]}" shell "rm -rf '$rootfs' && mkdir -p '$rootfs' && tar -xf '$dir/rootfs.tar' -C '$rootfs' && rm '$dir/rootfs.tar'"
    rm -f "$out/rootfs.tar"
    dns=${L2_DNS:-$("${adb[@]}" shell dumpsys connectivity | tr -d '\r' |
        sed -n 's/.*DnsAddresses: \[\([^]]*\)\].*/\1/p' | head -n 1 | tr -d ' /' | tr ',' '\n')}
    [ -n "$dns" ] || die "no DNS server found on the device; set L2_DNS"
    { while read -r server; do printf 'nameserver %s\n' "$server"; done <<<"$dns"; } > "$out/resolv.conf"
    "${adb[@]}" push "$out/resolv.conf" "$rootfs/etc/resolv.conf" >/dev/null
    in_chroot /usr/bin/apt-get -o APT::Sandbox::User=root -qq update
    in_chroot /usr/bin/apt-get -o APT::Sandbox::User=root -qq install -y --no-install-recommends \
        mesa-vulkan-drivers libvulkan-dev gcc libc6-dev || die "the rootfs packages did not install"
    "${adb[@]}" shell "touch '$dir/rootfs.ready'"
fi

"${adb[@]}" shell "mkdir -p '$dir/src' '$rootfs/opt/l2'"
for file in producer.c wire.c wire.h producer-build.sh; do
    "${adb[@]}" push "$here/$file" "$dir/src/$file" >/dev/null
done

"${adb[@]}" shell "cp '$dir'/src/* '$rootfs/opt/l2/'"
in_chroot /bin/sh /opt/l2/producer-build.sh /opt/l2 /opt/l2 | tee "$out/producer-build.log"

probe() { # <mode> <log>
    # A stuck probe must fail the run instead of holding the script forever.
    timeout "$((hold + 180))" "${adb[@]}" shell "cd '$dir' && CLASSPATH='$dir/l2probe.jar' app_process \
        -Dl2.lib='$dir/libl2probe.so' '$dir' L2Probe --mode=$1 --rootfs='$rootfs' \
        --socket='l2-zerocopy-$1' --marker='$dir/shown' --hold=$hold"
}

# The primary display id is not stable across ROMs; take the one SurfaceFlinger
# reports for HWC display 0 instead of hardcoding it.
primary_display=$("${adb[@]}" shell "dumpsys SurfaceFlinger --display-id" | tr -d '\r' |
    sed -n 's/^Display \([0-9]*\) (HWC display 0).*/\1/p')
[ -n "$primary_display" ] || die "cannot find the primary display id"

run_mode() { # <mode>
    local mode=$1 log=$out/$1.log capture=$out/$1.screencap marker x y w h
    "${adb[@]}" shell "rm -f '$dir/shown'"
    probe "$mode" >"$log" 2>&1 &
    local runner=$! start=$SECONDS
    # No sleep: an adb round trip already paces the poll, and the hold below
    # covers the capture.
    until "${adb[@]}" shell test -f "$dir/shown"; do
        ((SECONDS - start < 120)) || break
    done
    if ! "${adb[@]}" shell test -f "$dir/shown"; then
        wait "$runner" || true
        printf '%s: no layer was shown; log follows\n' "$mode" >&2
        sed -n '1,80p' "$log" >&2
        return 1
    fi
    marker=$("${adb[@]}" shell "cat '$dir/shown'" | tr -d '\r')
    read -r _ _ x y w h <<<"$marker"
    [ -n "$h" ] || { printf '%s: bad marker %s\n' "$mode" "$marker" >&2; wait "$runner" || true; return 1; }
    # A sleeping panel captures as pure black: SurfaceFlinger still holds the
    # layer, but the display is off. Wake it and wait for the power state, so the
    # capture cannot race the resume.
    "${adb[@]}" shell "input keyevent KEYCODE_WAKEUP"
    local wake_start=$SECONDS state
    while :; do
        state=$("${adb[@]}" shell dumpsys power | tr -d '\r')
        [[ $state == *mWakefulness=Awake* ]] && break
        ((SECONDS - wake_start < 15)) || { printf '%s: the panel did not wake\n' "$mode" >&2; break; }
    done
    "${adb[@]}" exec-out screencap -d "$primary_display" > "$capture"
    wait "$runner" || true
    grep -q 'probe: ok' "$log" || { printf '%s: the probe failed\n' "$mode" >&2; sed -n '1,120p' "$log" >&2; return 1; }
    python3 "$here/check-shot.py" "$capture" "$x" "$y" "$w" "$h" || return 1
    grep -E '^(producer|probe): ' "$log"
    return 0
}

printf 'setup: Vulkan report\n'
"${adb[@]}" shell "cd '$dir' && CLASSPATH='$dir/l2probe.jar' app_process -Dl2.lib='$dir/libl2probe.so' '$dir' L2Probe --mode=api" | tee "$out/api.log"

failures=0
for mode in $modes; do
    printf 'run: %s\n' "$mode"
    run_mode "$mode" || failures=$((failures + 1))
done
printf 'results: %s (failures: %d)\n' "$out" "$failures"
[ "$failures" = 0 ]
