#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build the Android probe on the host, with the tools of the synced LineageOS tree:
# the JNI library against the device's bionic headers and platform libraries, the
# Java class with javac and d8. Nothing here runs on the device.
#
# usage: build.sh <out-dir>
# TREE  the synced tree (default: $ASTRALOID_HOME/tree, else ~/.cache/astraloid/tree)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=${1:?usage: build.sh <out-dir>}
tree=${TREE:-}
if [ -z "$tree" ]; then
    home=${ASTRALOID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/astraloid}
    tree=$home/tree
fi
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
[ -d "$tree" ] || die "no synced tree at $tree: set TREE or sync one"

pick() { # <glob> <what>
    local found
    found=$(compgen -G "$1" | sort -V | tail -n 1) || true
    [ -n "$found" ] || die "$2 not found (looked for $1)"
    printf '%s\n' "$found"
}
clang_dir=$(pick "$tree/prebuilts/clang/host/linux-x86/clang-*/bin/clang" "the tree clang")
clang=$(dirname "$clang_dir")/clang
javac=$(pick "$tree/prebuilts/jdk/jdk*/linux-x86/bin/javac" "the tree javac")
d8=$tree/out/host/linux-x86/bin/d8
[ -x "$d8" ] || die "the tree d8 is missing at $d8"
android_jar=$(pick "$tree/prebuilts/sdk/current/public/android.jar" "the public android.jar")
libs=$(pick "$tree/out/target/product/*/system/lib64/libnativewindow.so" "the built platform libraries")
libs=$(dirname "$libs")

mkdir -p "$out/classes"
# The NDK sysroot the tree generated supplies bionic and the public NDK headers;
# cutils/native_handle.h comes from the tree's libcutils.
sysroot=$tree/out/soong/ndk/sysroot
[ -d "$sysroot/usr/include" ] || die "the tree NDK sysroot is missing at $sysroot"
[ -d "$tree/system/core/libcutils/include" ] || die "the tree libcutils headers are missing"

# The VNDK entry point AHardwareBuffer_createFromHandle is not in the NDK stub
# libraries, so the probe links against the platform libraries the tree built.
"$clang" --target=aarch64-linux-android35 "--sysroot=$sysroot" -DVK_USE_PLATFORM_ANDROID_KHR \
    -fPIC -shared -nostartfiles -O2 -Wall -Wextra -Werror \
    -isystem "$tree/system/core/libcutils/include" \
    -L "$libs" -Wl,-soname,libl2probe.so \
    -o "$out/libl2probe.so" "$here/l2probe.c" "$here/chroot-exec.c" \
    -lnativewindow -landroid -lvulkan -lcutils -llog -lc -ldl -lm
"$javac" -nowarn -source 8 -target 8 -bootclasspath "$android_jar" -d "$out/classes" \
    "$here/L2Probe.java"
"$d8" --output "$out/l2probe.jar" "$out/classes/L2Probe.class"
printf 'build: %s %s\n' "$out/libl2probe.so" "$out/l2probe.jar"
