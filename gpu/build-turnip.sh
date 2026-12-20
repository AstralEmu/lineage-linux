#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build Mesa's Turnip for aarch64 with the KGSL kernel-mode driver, against the
# glibc of an arm64 Debian rootfs, so the library loads in the device chroot.
#
# Distribution Mesa cannot drive this device: freedreno-kmds defaults to msm
# (mesa meson_options.txt), and the render node the Thor kernel exposes belongs
# to Qualcomm's downstream msm_drm, which the msm backend rejects. The kgsl
# backend exists in Mesa and this script is what enables it.
#
# The sysroot is the Debian arm64 rootfs used on the device, plus the -dev
# packages. To make one from the chroot gpu/run-on-device.sh installs:
#   adb -s <serial> exec-out "tar -C <chroot> -cf - --exclude=./proc --exclude=./sys \
#       --exclude=./dev --exclude=./opt/l1 ." | tar -xf - -C <sysroot>
#   (then, inside <sysroot>, the headers of libstdc++-14-dev, zlib1g-dev)
#
# Cross build on the host: 16 cores build Turnip in about one minute.
# usage: build-turnip.sh <sysroot> <output dir> [mesa version]
#   MESA_URL     tarball to use (default: the archive of the version)
#   MESA_SHA256  when set, the tarball must match it
set -euo pipefail
sysroot=${1:?usage: build-turnip.sh <sysroot> <output dir> [mesa version]}
out=${2:?usage: build-turnip.sh <sysroot> <output dir> [mesa version]}
version=${3:-25.0.7}          # the release the chroot's Debian ships
url=${MESA_URL:-https://archive.mesa3d.org/mesa-$version.tar.xz}

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
for tool in clang clang++ llvm-ar llvm-strip llvm-ranlib meson ninja python3 curl; do
    command -v "$tool" >/dev/null || die "$tool is missing"
done
[ -f "$sysroot/usr/include/stdio.h" ] || die "$sysroot is not an arm64 sysroot: no stdio.h"
[ -f "$sysroot/usr/include/c++/14/vector" ] || die "$sysroot has no libstdc++ headers (libstdc++-14-dev)"
[ -f "$sysroot/usr/include/zlib.h" ] || die "$sysroot has no zlib headers (zlib1g-dev)"

mkdir -p "$out"
work=$out/mesa-$version
if [ ! -d "$work" ]; then
    tarball=$out/mesa-$version.tar.xz
    [ -f "$tarball" ] || curl -fL --proto '=https' --tlsv1.2 --retry 3 -o "$tarball" "$url"
    if [ -n "${MESA_SHA256:-}" ]; then
        echo "$MESA_SHA256  $tarball" | sha256sum --check --strict --quiet -
    fi
    tar -xf "$tarball" -C "$out"
fi

# meson runs a build-machine Python for its module checks and a host Python for
# code generation: one interpreter with mako, packaging and yaml serves both.
venv=$out/venv
if [ ! -x "$venv/bin/python3" ]; then
    python3 -m venv "$venv"
    "$venv/bin/pip" -q install mako packaging pyyaml
fi
export PATH=$venv/bin:$PATH

cross=$out/cross-aarch64.txt
cat > "$cross" <<CROSS
[binaries]
c = 'clang'
cpp = 'clang++'
ar = 'llvm-ar'
strip = 'llvm-strip'
ranlib = 'llvm-ranlib'

[host_machine]
system = 'linux'
cpu_family = 'aarch64'
cpu = 'aarch64'
endian = 'little'

[properties]
sys_root = '$sysroot'
needs_exe_wrapper = false

[built-in options]
c_args = ['--target=aarch64-linux-gnu', '--sysroot=$sysroot', '-I$sysroot/usr/include/c++/14', '-I$sysroot/usr/include/aarch64-linux-gnu/c++/14']
cpp_args = ['--target=aarch64-linux-gnu', '--sysroot=$sysroot', '-I$sysroot/usr/include/c++/14', '-I$sysroot/usr/include/aarch64-linux-gnu/c++/14']
c_link_args = ['--target=aarch64-linux-gnu', '--sysroot=$sysroot', '-fuse-ld=lld']
cpp_link_args = ['--target=aarch64-linux-gnu', '--sysroot=$sysroot', '-fuse-ld=lld']
CROSS

# Turnip alone, with the kgsl backend and no window system: the smallest build
# that answers the question.
if [ ! -d "$work/build" ]; then
    ( cd "$work" && meson setup build --cross-file="$cross" \
        -Dvulkan-drivers=freedreno -Dfreedreno-kmds=kgsl \
        -Dgallium-drivers= -Dplatforms= -Dbuild-tests=false \
        -Dglx=disabled -Degl=disabled -Dgles1=disabled -Dgles2=disabled -Dopengl=false \
        -Dllvm=disabled -Dgallium-rusticl=false -Dvideo-codecs= -Dzstd=disabled \
        -Dvalgrind=disabled -Dshader-cache=disabled -Dtools= )
fi
ninja -C "$work/build"

so=$work/build/src/freedreno/vulkan/libvulkan_freedreno.so
cat > "$work/build/src/freedreno/vulkan/freedreno_icd.kgsl.json" <<JSON
{
    "ICD": {
        "api_version": "1.4.305",
        "library_path": "/opt/turnip/libvulkan_freedreno.so"
    },
    "file_format_version": "1.0.0"
}
JSON
case $(file -b "$so") in
    *aarch64*) ;;
    *) die "$so is not an aarch64 library" ;;
esac
grep -aq '/dev/kgsl-3d0' "$so" || die "$so carries no kgsl backend"
printf 'turnip with kgsl: %s\nICD: %s\n' "$so" "$work/build/src/freedreno/vulkan/freedreno_icd.kgsl.json"
