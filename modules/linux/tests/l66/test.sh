#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L66: the open-shell and own-home denials of the enforcing runtime (ROM
# d961ef3, console 156ea02, 2026-12-30).
#
# "Open terminal" answers "The terminal did not open" because the pty's own
# ioctls are not in the platform allowlist: private/domain.te grants every
# domain devpts:chr_file ioctl unpriv_tty_ioctls (TCGETS..TIOCGPGRP) and a
# plain allow of ioctl (0001) carries no value, so unlockpt's TIOCSPTLCK is
# refused on the pty master (dmesg serials 70, 72, 74: { ioctl }
# ioctlcmd=0x5431 on /dev/pts/ptmx; the ioctl open_pty and open_host_pty
# issue, sysops_linux.c:541 and :1095, with TIOCGPTPEER never reached).
# The container start fails on the chroot fallback of switch_root
# (sysops_linux.c:323, serial 51 in the real namespaces, serials 71 and 73
# inside the container's user namespace), prepare_own_home cannot build the
# container's home on the person's storage (server.c, serials 47, 48, 49:
# { write } on the folder named 0), the removable-volume walk misses the
# search of /mnt/media_rw (serial 50) and the gamepad probe cannot read the
# input devices' capabilities/key (serial 52: { read } on the sysfs file
# named key). The anchors are checked on the platform policy after the
# module's platform patches, as tests/l40 does, and the composed policy
# still compiles with its neverallows on (tests/l18/build.sh). Nothing here
# starts a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l66-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }
cachedir=${L66_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l66}

# A given, built or PATH checkpolicy for the neverallow compile; the same
# rule as tests/l18: no compile, no pass.
checkpolicy=${CHECKPOLICY:-$(command -v checkpolicy || printf %s "$cachedir/selinux/checkpolicy/checkpolicy")}
[ -x "$checkpolicy" ] || die "no checkpolicy at $checkpolicy: install it or set CHECKPOLICY"

sepolicy_pin=50f04a0f2c10954c74fb4df1947db338332430d8
if ! git -C "$cachedir/pin-sepolicy" rev-parse -q --verify HEAD >/dev/null 2>&1; then
    mkdir -p "$cachedir/pin-sepolicy"
    git -C "$cachedir/pin-sepolicy" init -q
    git -C "$cachedir/pin-sepolicy" fetch -q --depth 1 \
        https://github.com/LineageOS/android_system_sepolicy "$sepolicy_pin"
    git -C "$cachedir/pin-sepolicy" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cachedir/pin-sepolicy" rev-parse HEAD)" = "$sepolicy_pin" ] \
    || die "the pinned platform policy is not at $sepolicy_pin"
[ -z "$(git -C "$cachedir/pin-sepolicy" status --porcelain)" ] \
    || die "the pinned platform policy checkout is modified"

prepare_platform() { # <destination>
    rm -rf "$1"
    cp -a "$cachedir/pin-sepolicy" "$1"
    for patch in "$root"/modules/linux/platform-patches/*.patch; do
        git -C "$1" apply --check "$patch" \
            || die "$(basename "$patch") no longer applies to the pinned platform policy"
        git -C "$1" apply "$patch"
    done
}

checks() { # <target>: the anchors of the open-shell and own-home grants
    local te="$1/private/pc_containerd.te" failed=0
    [ -f "$te" ] || die "the platform policy file is missing"
    if [ "$(grep -c 'pc_containerd' "$te")" -lt 40 ]; then
        printf "FAIL D0 the platform policy lost the pc_containerd domain\n"
        failed=1
    fi
    grep -Eq "^allowxperm pc_containerd devpts:chr_file ioctl { 0x40045431 0x80005441 };$" "$te" \
        || { printf "FAIL S1 the pty master ioctls carry no value (TIOCSPTLCK, TIOCGPTPEER)\n"; failed=1; }
    grep -Eq "^allow pc_containerd self:capability sys_chroot;$" "$te" \
        || { printf "FAIL S2 the container start cannot chroot in its real namespaces\n"; failed=1; }
    grep -Eq "^allow pc_containerd self:cap_userns sys_chroot;$" "$te" \
        || { printf "FAIL S3 the open shell cannot chroot inside the user namespace\n"; failed=1; }
    grep -Eq "^allow pc_containerd media_rw_data_file:dir { write add_name create setattr };$" "$te" \
        || { printf "FAIL S4 the own home cannot be made on the person's storage\n"; failed=1; }
    grep -Eq "^allow pc_containerd mnt_media_rw_file:dir search;$" "$te" \
        || { printf "FAIL S5 the removable volume walk cannot search the mount folder\n"; failed=1; }
    grep -Eq "^allow pc_containerd sysfs:file { open read };$" "$te" \
        || { printf "FAIL S6 the gamepad probe cannot read the capabilities key\n"; failed=1; }
    grep -qxF "allow pc_containerd tmpfs:dir create_dir_perms;" "$te" \
        || { printf "FAIL S8 the folders of /run and /dev/shm cannot be removed or renamed\n"; failed=1; }
    grep -qxF "allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms;" "$te" \
        || { printf "FAIL S9 files, links, sockets and pipes of /run and /dev/shm are refused (flock of the base packages)\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms;" "$te" \
        || { printf "FAIL S10 no pipe or socket can be made in the container tree (/tmp)\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:dir create_dir_perms;" "$te" \
        || { printf "FAIL S11 the folders of the home cannot be removed or renamed\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:file { create_file_perms map };" "$te" \
        || { printf "FAIL S12 no file of the home can be created or read\n"; failed=1; }
    grep -qxF "typeattribute pc_containerd mlstrustedsubject;" "$te" \
        || { printf "FAIL S13 the files the Android apps left in the home carry categories the daemon cannot read\n"; failed=1; }
    grep -qxF "net_domain(pc_containerd)" "$te" \
        || { printf "FAIL S14 the containers have no network socket (apk cannot install anything)\n"; failed=1; }
    if grep -Eq "^permissive pc_containerd;$" "$te"; then
        printf "FAIL S7 the daemon stayed permissive (no permissive statement)\n"
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "ok S1 the pty master carries TIOCSPTLCK and TIOCGPTPEER (allowxperm)"
    printf "%s\n" "ok S2 the container start chroots in its real namespaces"
    printf "%s\n" "ok S3 the open shell chroots inside the user namespace"
    printf "%s\n" "ok S4 the own home is made on the person's storage"
    printf "%s\n" "ok S5 the removable volume walk searches the mount folder"
    printf "%s\n" "ok S6 the gamepad probe reads the capabilities key"
    printf "%s\n" "ok S7 the daemon stays enforced (no permissive statement)"
    printf "%s\n" "ok S8 allow pc_containerd tmpfs:dir create_dir_perms"
    printf "%s\n" "ok S9 allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms"
    printf "%s\n" "ok S10 allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms"
    printf "%s\n" "ok S11 allow pc_containerd media_rw_data_file:dir create_dir_perms"
    printf "%s\n" "ok S12 allow pc_containerd media_rw_data_file:file { create_file_perms map }"
    printf "%s\n" "ok S13 typeattribute pc_containerd mlstrustedsubject"
    printf "%s\n" "ok S14 net_domain(pc_containerd)"
    printf "%s\n" "14 checks, 0 failed"
}

prepare_platform "$work/platform"
out=$(checks "$work/platform") || { printf "%s\n" "$out" >&2; die "a check fails on the patched platform policy"; }
grep -Eq "^14 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
printf "%s\n" "$out"

# The composed policy still compiles, neverallows on: build.sh of tests/l18
# expands the private policy with the platform's macros, the xperm lines the
# upstream checkpolicy cannot parse ride out, checkpolicy keeps its checks.
bash "$root/modules/linux/tests/l18/build.sh" "$work/platform" "$work/final.conf" \
    >/dev/null 2>"$work/final.m4" || die "the m4 expansion fails"
python3 -I "$root/modules/linux/tests/l18/strip_xperm_l18.py" "$work/final.conf" \
    2>"$work/final.strip"
"$checkpolicy" -M -c 30 -o "$work/final.bin" "$work/final.conf" >"$work/final.log" 2>&1 \
    || { tail -20 "$work/final.log" >&2; die "the enforcing policy does not compile"; }
printf "compiled: %s\n" "checkpolicy -M -c 30 on the patched platform policy"

# The red runs: one anchor per check, the platform copy is mutated and the
# check that guards it must go red, alone.
red() { # <label> <expected id> <sed expression>
    local label=$1 want=$2 expression=$3 copy out status=0
    copy="$work/$label"
    prepare_platform "$copy"
    sed -i "$expression" "$copy/private/pc_containerd.te"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(printf "%s\n" "$out" | grep ^FAIL | head -n 3)"
    [ "$(printf "%s\n" "$out" | grep -c "^FAIL ")" = 1 ] \
        || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-allowxperm S1 "/^allowxperm pc_containerd devpts:chr_file ioctl { 0x40045431 0x80005441 };$/d"
red no-real-chroot S2 "/^allow pc_containerd self:capability sys_chroot;$/d"
red no-userns-chroot S3 "/^allow pc_containerd self:cap_userns sys_chroot;$/d"
red no-own-home S4 "/^allow pc_containerd media_rw_data_file:dir { write add_name create setattr };$/d"
red no-volume-search S5 "/^allow pc_containerd mnt_media_rw_file:dir search;$/d"
red no-key-read S6 "/^allow pc_containerd sysfs:file { open read };$/d"
red no-own-tmpfs-dirs S8 "/^allow pc_containerd tmpfs:dir create_dir_perms;$/d"
red no-own-tmpfs-files S9 "/^allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms;$/d"
red no-tree-pipes S10 "/^allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms;$/d"
red no-home-dirs S11 "/^allow pc_containerd media_rw_data_file:dir create_dir_perms;$/d"
red no-home-files S12 "/^allow pc_containerd media_rw_data_file:file { create_file_perms map };$/d"
red no-home-categories S13 "/^typeattribute pc_containerd mlstrustedsubject;$/d"
red no-network S14 "/^net_domain(pc_containerd)$/d"
red permissive-back S7 '$ a\permissive pc_containerd;'

# The id-mapped home carries a project map: f2fs resolves the project of a new file through the mount's
# namespace and answers EINVAL without one (console 156ea02, ROM a102494).
grep -qF 'write_proc_file(pid, "projid_map", "0 0 1' "$root"/modules/linux/patches/PcTerminal/*.patch \
    || die "S15 no file of the home can be created: the mount namespace has no project map"
printf "%s\n" "ok S15 the storage mount namespace maps the default project"

# The layout of every platform patch set, through the tool itself.
python3 "$root/tools/platform_patches.py" check \
    || die "the platform patch layout failed"

printf "%s\n" "l66 tests passed"
