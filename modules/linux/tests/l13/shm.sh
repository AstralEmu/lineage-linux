#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L13: a Linux graphical client's shared memory reaches the compositor.
#
# The wl_shm pool of a client is a memfd the client sends to the compositor (PcWayland, system_app).
# On ROM efdbdeb (Enforcing, console 156ea02) the memfd took the generic tmpfs type and SELinux refused
# the compositor its read and write: "avc: denied { read write } for comm=ageos.pcwayland
# path=/memfd:mesa-shared (deleted) dev=tmpfs scontext=u:r:system_app:s0 tcontext=u:object_r:tmpfs:s0
# tclass=file", then "wl_display#1: error 1: invalid arguments for wl_shm@24.create_pool".
# The platform patch 0009 gives pc_containerd a tmpfs type of its own (tmpfs_domain) and grants the
# compositor that type only. This test applies the module's platform patches to the pinned platform
# policy and checks every rule of 0009, then proves each check bites by mutating one anchor.
# No generic tmpfs grant, no neverallow edit and no permissive statement may appear.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l13-shm.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

cache=${L13_SEPOLICY_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l13/sepolicy}
sepolicy_pin=50f04a0f2c10954c74fb4df1947db338332430d8
if [ ! -d "$cache/.git" ]; then
    mkdir -p "$cache"
    git -C "$cache" init -q
    git -C "$cache" fetch -q --depth 1 https://github.com/LineageOS/android_system_sepolicy "$sepolicy_pin"
    git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$sepolicy_pin" ] || die "$cache is not at the pin $sepolicy_pin"

prepare() { # <destination>: the platform pin with every platform patch applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$cache" "$dest"
    for patch in "$root"/modules/linux/platform-patches/*.patch; do
        git -C "$dest" apply "$patch" || die "the platform patch ${patch##*/} no longer applies to its pin"
    done
}

checks() { # <copy>: S1..S5 on the patched private/pc_containerd.te
    local te=$1/private/pc_containerd.te failed=0 rules
    rules=$(grep -v '^[[:space:]]*#' "$te")
    has() { grep -Fxq -- "$2" <<< "$rules" || { printf 'FAIL %s %s\n' "$1" "$3"; failed=1; }; }
    has S1 'type pc_containerd_tmpfs, file_type;' 'the domain has no tmpfs type of its own'
    has S2 'tmpfs_domain(pc_containerd)' 'the memfds of the domain keep the generic tmpfs type'
    has S3 'allow system_app pc_containerd_tmpfs:file { read write getattr map };' 'the compositor may not use the client pool'
    has S4 'allow pc_containerd pc_containerd_tmpfs:file create_file_perms;' 'the daemon lost its grants on the files it creates on tmpfs'
    has S6 'allow pc_containerd pc_containerd_tmpfs:file mounton;' 'the daemon cannot bind-mount the container /dev files any more'
    if grep -Eq 'allow system_app tmpfs:|allow system_app [a-z_]*tmpfs:file \*|permissive' <<< "$rules"; then
        printf 'FAIL S5 a generic tmpfs grant or a permissive statement crept in\n'
        failed=1
    fi
    if grep -Eq 'allow system_app pc_containerd:fifo_file|allow pc_containerd system_app:fifo_file [^;]*(write|getattr)' <<< "$rules"; then
        printf 'FAIL S7 a fifo_file rule between system_app and pc_containerd has no denial behind it\n'
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf 'ok S1 pc_containerd has its own tmpfs type\n'
    printf 'ok S2 the domain creates its memfds with it (tmpfs_domain)\n'
    printf 'ok S3 the compositor uses the client pool and nothing generic\n'
    printf 'ok S4 the daemon keeps its grants on the tmpfs files it creates\n'
    printf 'ok S5 no generic tmpfs grant, no permissive statement\n'
    printf 'ok S6 the daemon keeps mounton on the files it bind-mounts\n'
    printf 'ok S7 no fifo_file rule without a denial\n'
    printf '7 checks, 0 failed\n'
}

prepare "$work/patched"
out=$(checks "$work/patched") || { printf '%s\n' "$out" >&2; die "a check fails on the patched platform policy"; }
grep -Fxq '7 checks, 0 failed' <<< "$out" || die "unexpected summary: $out"
printf '%s\n' "$out"
printf 'pin: platform sepolicy %s\n' "$sepolicy_pin"

red() { # <label> <id> <sed expression>: one mutation, one check red
    local label=$1 want=$2 expression=$3 copy=$work/$1 out status=0
    prepare "$copy"
    sed -i "$expression" "$copy/private/pc_containerd.te"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(grep '^FAIL' <<< "$out" | head -n 3)"
    [ "$(grep -c '^FAIL ' <<< "$out")" = 1 ] || die "$label: more than one check went red"
    printf 'red %s: %s\n' "$label" "$want"
}
red no-type S1 '/^type pc_containerd_tmpfs, file_type;$/d'
red no-transition S2 '/^tmpfs_domain(pc_containerd)$/d'
red no-compositor-grant S3 '/^allow system_app pc_containerd_tmpfs:file { read write getattr map };$/d'
red no-daemon-grant S4 '/^allow pc_containerd pc_containerd_tmpfs:file create_file_perms;$/d'
red generic-grant S5 '$ a\allow system_app tmpfs:file { read write };'
red no-mounton S6 '/^allow pc_containerd pc_containerd_tmpfs:file mounton;$/d'
red fifo-rule S7 '$ a\allow system_app pc_containerd:fifo_file { read write getattr };'
printf 'l13 shm tests passed\n'
