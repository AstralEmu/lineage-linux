#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Render with Mesa Turnip on KGSL inside an arm64 chroot on a rooted device, using
# the distribution's packages: no ROM, kernel or Mesa rebuild.
# The device is picked by adb (ANDROID_SERIAL when several are attached).
#   L1_IMAGE       container image of the rootfs (default: docker.io/library/debian:stable-slim)
#   L1_DEVICE_DIR  directory on the device (default: /data/local/tmp/lineage-linux-l1)
#   L1_OUT         host directory for the results (default: cache directory)
# usage: run-on-device.sh [--clean]
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
image=${L1_IMAGE:-docker.io/library/debian:stable-slim}
dir=${L1_DEVICE_DIR:-/data/local/tmp/lineage-linux-l1}
out=${L1_OUT:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l1/out}

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
# The directory is removed by --clean and passed to the device shell.
[[ $dir =~ ^/data/local/tmp/[A-Za-z0-9_.-]+$ && $dir != */.* ]] ||
    die "L1_DEVICE_DIR must be a plain directory name under /data/local/tmp"

adb root >/dev/null
adb wait-for-device
[ "$(adb shell id -u)" = 0 ] || die "adb cannot run as root on this device"

if [ "${1:-}" = --clean ]; then
    # The mounts only exist inside each run's namespace, so nothing is bound here.
    adb shell "rm -rf '$dir'"
    exit 0
fi
[ $# = 0 ] || die "usage: run-on-device.sh [--clean]"
[ "$(adb shell uname -m)" = aarch64 ] || die "the device is not arm64"
adb shell test -c /dev/kgsl-3d0 || die "no /dev/kgsl-3d0: not a KGSL device"

mkdir -p "$out"
root=$dir/rootfs
adb shell "mkdir -p '$dir/src'"
if ! adb shell test -f "$dir/rootfs.ready"; then
    ctr=$(podman create --arch arm64 "$image")
    trap 'podman rm "$ctr" >/dev/null' EXIT
    podman export -o "$out/rootfs.tar" "$ctr"
    adb push "$out/rootfs.tar" "$dir/rootfs.tar" >/dev/null
    adb shell "rm -rf '$root' && mkdir -p '$root' && tar -xf '$dir/rootfs.tar' -C '$root' && rm '$dir/rootfs.tar' && touch '$dir/rootfs.ready'"
    rm "$out/rootfs.tar"
fi
clang --target=aarch64-linux-gnu -ffreestanding -nostdlib -static -O2 \
    -fno-stack-protector -fuse-ld=lld -Wall -Wextra -Werror \
    -o "$out/mountns" "$here/mountns.c"
# A library a previous run left behind must never be picked up by the copy
# below: only this run's files reach the chroot.
adb shell "rm -f '$dir/src/libvulkan_freedreno.so' '$dir/src/freedreno_icd.kgsl.json' '$root/opt/l1/libvulkan_freedreno.so'"
for f in device-chroot.sh build-and-run.sh vk-offscreen.c triangle.vert triangle.frag; do
    adb push "$here/$f" "$dir/src/$f" >/dev/null
done
adb shell "mkdir -p '$root/opt/l1' && cp '$dir'/src/* '$root/opt/l1/'"

# init's mount table must come back unchanged: a mount that escapes the chroot's
# namespace shows up here, and so does anything unmounted from it.
init_mounts() { adb shell sha256sum /proc/1/mountinfo | tr -d '\r' | cut -d' ' -f1; }
mounts_before=$(init_mounts)
in_chroot() { adb shell "sh '$dir/src/device-chroot.sh' '$root' $*"; }

# Android has no /etc/resolv.conf to share; use the resolvers of the active network.
dns=${L1_DNS:-$(adb shell dumpsys connectivity | tr -d '\r' |
    sed -n 's/.*DnsAddresses: \[\([^]]*\)\].*/\1/p' | head -n 1 | tr -d ' /' | tr ',' '\n')}
if [ -z "$dns" ]; then
    gateway=$(adb shell ip route | tr -d '\r' | awk '$1 == "default" { print $3; exit }')
    die "no DNS server found on the device; set L1_DNS (the gateway is ${gateway:-unknown})"
fi
while read -r server; do
    printf 'nameserver %s\n' "$server"
done <<< "$dns" > "$out/resolv.conf"
adb push "$out/resolv.conf" "$root/etc/resolv.conf" >/dev/null
adb push "$out/mountns" "$dir/src/mountns" >/dev/null
adb shell "cp '$dir/src/mountns' '$root/opt/l1/' && chmod 755 '$dir/src/mountns'"

# A Turnip built with the kgsl backend (gpu/build-turnip.sh): the distribution
# package has none, and the msm backend rejects Qualcomm's msm_drm node.
icd=
if [ -n "${L1_TURNIP_DIR:-}" ]; then
    # Pushed straight into the chroot's /opt/turnip: going through $dir/src and
    # /opt/l1 tested whatever earlier runs had left there, not this library.
    adb shell "mkdir -p '$root/opt/turnip'"
    for f in libvulkan_freedreno.so freedreno_icd.kgsl.json; do
        [ -f "$L1_TURNIP_DIR/$f" ] || die "$L1_TURNIP_DIR/$f is missing"
        adb push "$L1_TURNIP_DIR/$f" "$root/opt/turnip/$f" >/dev/null
    done
    chmod 644 "$root/opt/turnip"/* 2>/dev/null || adb shell "chmod 644 '$root/opt/turnip'/*"
    icd="VK_ICD_FILENAMES=/opt/turnip/freedreno_icd.kgsl.json"
fi

# APT's unprivileged user has no network group on Android.
in_chroot apt-get -o APT::Sandbox::User=root -qq update
in_chroot apt-get -o APT::Sandbox::User=root -qq install -y --no-install-recommends \
    mesa-vulkan-drivers libvulkan-dev glslang-tools gcc libc6-dev
{
    adb shell 'getprop ro.soc.model; uname -r; getenforce'
    in_chroot "dpkg-query -W mesa-vulkan-drivers"
    in_chroot $icd sh /opt/l1/build-and-run.sh /opt/l1/work turnip
} | tee "$out/run.log"
[ "$(init_mounts)" = "$mounts_before" ] ||
    die "init's mount table changed during the run: the chroot's mounts escaped their namespace"
adb pull "$root/opt/l1/work/render.ppm" "$out/render.ppm" >/dev/null
printf 'results: %s\n' "$out"
