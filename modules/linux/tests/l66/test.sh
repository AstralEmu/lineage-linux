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
# ROM 1798644116 (console 156ea02, 2026-12-30 evening, Enforcing) adds the
# denials this suite red-tests too: the sudo pty (its manager's TIOCGPTN and
# the pty slave lock, S1 and S16), the apk symlink renames (S17), the
# compositor's wayland socket (S18), the fontconfig caches (S19 and S20), the
# 0x5413 ioctls the platform allowlist misses on the trees' files and the
# daemon's own pipes (S21 to S23) and the device nodes a refused delete
# leaves behind (S24, the pin test of PcTerminal patch 0021).
# ROM build 1798660868 (installed with the Updater, the console pass of the main session)
# adds: the QML JIT of the graphical apps (S25, the process execmem; the
# JIT memfd execmod stays ungranted), the /dev/dri walk (S26), the compositor's
# keymap memfd (S27), the core_pattern read of the Qt crash handler (S28) and the own
# labelled proc files of the user-namespace defaults bwrap reads (S29 to S32).
# The console pass of ROM 1798667605 (2026-12-30 23:55, Enforcing, build E of
# 196895e) red-tests the map of the keymap memfd and the getattr of
# core_pattern (S27 and S28 extended), the setpcap of the user-namespace
# root bwrap becomes (S33), the own gpu_device label of the /dev/dri folder
# and its file-contexts test-data line (S34 and S35) and the storage of
# rootless podman on the id-mapped home: the mounton of the home folder, the
# whiteout char nodes of the overlaid trees, the reparent of move_mount and
# the proc_stat read (S36 to S39). The selinuxfs write and the nsfs getattr
# of the same pass have no type named in their record and stay ungranted;
# bwrap's umount old-root and loopback failures log no avc (not policy).
#
# The second console pass of ROM 6c774a8 (2026-12-31): the /proc/uptime read
# of podman info, the fresh /proc mount and the nsfs probe of bwrap, the
# busybox symlinks of podman's alpine rootfs, the /dev/snd walk of the
# daemon's own device list (HOST_DEVICES of src/mounts.c:43) and the
# TIOCGWINSZ probe of the pulse pid file (S40 to S48).
#
# The third pass of the same day (the neverallow rule): the two carveouts the
# platform neverallows carried are withdrawn. The proc:dir mounton grant of
# bwrap and the sysfs:file read of the gamepad probe leave with their private/
# domain.te and private/coredomain.te exemption lines; the probe instead asks
# the event node it already ships for its key bitmap (EVIOCGBIT(EV_KEY, 96),
# the one ioctl command the headers compute, granted alone by allowxperm) and
# the fresh proc mounts over a folder the grants already cover (S42 keeps
# proc:filesystem mount). S41, S49 and S50 refuse the return of any of the
# three carveouts, S6 carries the event-node probe, and a guard refuses every
# neverallow edit of a platform patch beyond the six documented exemptions of
# 0001 (tests/l66/neverallow_guard.py, its reds below).
#
# The fourth console pass of ROM 8ff98df (2026-12-31 23:28, Enforcing): the
# setns handles of the open shell (open_namespaces at PcTerminal pin
# containerd/src/sysops_linux.c:518-633: /proc/<pid>/ns/<ns> opened O_RDONLY
# before every setns) reach their read check on the nsfs type the second
# pass labelled: audit 41-49, six inodes (4026534383..4392), nine { read }
# records on nsfs:file (S51). An open(O_RDONLY) needs { open read }; the
# kernel checks read before open, so the denied read is the record that
# appears; 0001 already granted these very files { open read } while they
# fell to unlabeled.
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

# The ioctl command the probe asks, computed from the headers the daemon
# compiles against: EVIOCGBIT(EV_KEY, 96) of <linux/input.h> and <sys/ioctl.h>
# (_IOC(_IOC_READ, 'E', 0x21, 96)). No literal is trusted without the
# computation; the daemon's own expression (PcTerminal patch 0023) is the
# same macro call, so the policy value and the code stay one value.
event_xperm=$(printf '%s
' \
    '#include <linux/input.h>' \
    '#include <sys/ioctl.h>' \
    '#include <stdio.h>' \
    'int main(void){ printf("%#010x", (unsigned)EVIOCGBIT(EV_KEY, 96)); return 0; }' \
    > "$work/xperm.c" && cc -o "$work/xperm" "$work/xperm.c" && "$work/xperm")
[ "$event_xperm" = "0x80604521" ] \
    || die "the headers compute EVIOCGBIT(EV_KEY, 96) = $event_xperm, the policy pins 0x80604521"
printf '%s\n' "computed: EVIOCGBIT(EV_KEY, 96) of the headers = $event_xperm"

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
    grep -Eq "^allowxperm pc_containerd devpts:chr_file ioctl { 0x40045431 0x80005441 0x80045430 0x540a };" "$te" \
        || { printf "FAIL S1 the pty master ioctls carry no value (TIOCSPTLCK, TIOCGPTPEER, TIOCGPTN and TCXONC)\n"; failed=1; }
    grep -Eq "^allow pc_containerd self:capability sys_chroot;$" "$te" \
        || { printf "FAIL S2 the container start cannot chroot in its real namespaces\n"; failed=1; }
    grep -Eq "^allow pc_containerd self:cap_userns sys_chroot;$" "$te" \
        || { printf "FAIL S3 the open shell cannot chroot inside the user namespace\n"; failed=1; }
    grep -Eq "^allow pc_containerd media_rw_data_file:dir { write add_name create setattr };$" "$te" \
        || { printf "FAIL S4 the own home cannot be made on the person's storage\n"; failed=1; }
    grep -Eq "^allow pc_containerd mnt_media_rw_file:dir search;$" "$te" \
        || { printf "FAIL S5 the removable volume walk cannot search the mount folder\n"; failed=1; }
    grep -Eq "^allow pc_containerd input_device:chr_file { open read ioctl };$" "$te" \
        || { printf "FAIL S6 the gamepad probe cannot ask the event node (open, read, ioctl)\n"; failed=1; }
    grep -Eq "^allowxperm pc_containerd input_device:chr_file ioctl $event_xperm;$" "$te" \
        || { printf "FAIL S6 the event node carries no single EVIOCGBIT(EV_KEY) ioctl value\n"; failed=1; }
    if grep -qxF "allow pc_containerd sysfs:file { open read };" "$te"; then
        printf "FAIL S6 the capabilities/key read of the sysfs probe came back\n"
        failed=1
    fi
    if grep -q "pc_containerd" "$1/private/coredomain.te"; then
        printf "FAIL S6 the sysfs carveout of the coredomain neverallow came back\n"
        failed=1
    fi
    grep -qxF "allow pc_containerd tmpfs:dir create_dir_perms;" "$te" \
        || { printf "FAIL S8 the folders of /run and /dev/shm cannot be removed or renamed\n"; failed=1; }
    grep -qxF "allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms;" "$te" \
        || { printf "FAIL S9 files, links, sockets and pipes of /run and /dev/shm are refused (flock of the base packages)\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms;" "$te" \
        || { printf "FAIL S10 no pipe or socket can be made in the container tree (/tmp)\n"; failed=1; }
    grep -qxF "genfscon proc /sys/kernel/overflowuid u:object_r:proc_kernel_overflow:s0" "$1/private/genfs_contexts" \
        || { printf "FAIL S31 the overflowuid proc file carries no own label\n"; failed=1; }
    grep -qxF "genfscon proc /sys/kernel/overflowgid u:object_r:proc_kernel_overflow:s0" "$1/private/genfs_contexts" \
        || { printf "FAIL S32 the overflowgid proc file carries no own label\n"; failed=1; }
    grep -qxF "allow pc_containerd self:cap_userns setpcap;" "$te" \
        || { printf "FAIL S33 bwrap cannot adjust the capabilities of its user-namespace root\n"; failed=1; }
    grep -Eq "^/dev/dri[[:space:]]+u:object_r:gpu_device:s0$" "$1/private/file_contexts" \
        || { printf "FAIL S34 the /dev/dri folder answers the generic device label (no own gpu_device label)\n"; failed=1; }
    grep -Eq "^/dev/dri[[:space:]]+gpu_device$" "$1/contexts/file_contexts_test_data" \
        || { printf "FAIL S35 the gpu_device label of /dev/dri has no file-contexts test data\n"; failed=1; }
    grep -qxF "allow pc_containerd proc_stat:file { open read };" "$te" \
        || { printf "FAIL S36 podman cannot read /proc/stat\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:dir mounton;" "$te" \
        || { printf "FAIL S37 the podman storage cannot mount over the id-mapped home\n"; failed=1; }
    grep -qxF "allow pc_containerd { media_rw_data_file pc_linux_data_file }:chr_file create;" "$te" \
        || { printf "FAIL S38 the overlay whiteouts (0:0 char nodes) cannot be created\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_linux_data_file:dir reparent;" "$te" \
        || { printf "FAIL S39 the tree mounts cannot be reparented (move_mount)\n"; failed=1; }
    grep -qxF "allow pc_containerd proc_uptime:file { open read };" "$te" \
        || { printf "FAIL S40 the container shell cannot read /proc/uptime (podman info fails on it)\n"; failed=1; }
    if grep -qxF "allow pc_containerd proc:dir mounton;" "$te"; then
        printf "FAIL S41 the proc mounton grant came back (it rode the domain.te carveout)\n"
        failed=1
    fi
    grep -qxF "allow pc_containerd proc:filesystem mount;" "$te" \
        || { printf "FAIL S42 the proc instance of bwrap carries no superblock mount\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:lnk_file create;" "$te" \
        || { printf "FAIL S43 podman cannot build the busybox command symlinks of the alpine rootfs\n"; failed=1; }
    grep -qxF "allow pc_containerd audio_device:dir read;" "$te" \
        || { printf "FAIL S44 the device watcher cannot list /dev/snd\n"; failed=1; }
    grep -qxF "allowxperm pc_containerd tmpfs:file ioctl 0x5413;" "$te" \
        || { printf "FAIL S45 the pulse pid file probe carries no TIOCGWINSZ\n"; failed=1; }
    grep -qxF "type nsfs, fs_type;" "$te" \
        || { printf "FAIL S46 the nsfs filesystem type stays unlabeled\n"; failed=1; }
    grep -qxF "allow pc_containerd nsfs:file getattr;" "$te" \
        || { printf "FAIL S47 the namespace files cannot be probed\n"; failed=1; }
    grep -qxF "genfscon nsfs / u:object_r:nsfs:s0" "$1/private/genfs_contexts" \
        || { printf "FAIL S48 nsfs carries no genfs label\n"; failed=1; }
    grep -qxF "allow pc_containerd nsfs:file { open read };" "$te" \
        || { printf "FAIL S51 the open shell cannot open the namespace files it joins (setns handles)\n"; failed=1; }
    grep -qxF "neverallow { domain -dexopt_chroot_setup -init } proc:{ file dir } mounton;" "$1/private/domain.te" \
        || { printf "FAIL S49 the proc mounton neverallow is not the platform line (a carveout edited it)\n"; failed=1; }
    grep -qxF "neverallow { domain -dexopt_chroot_setup -init -zygote } proc_type:{ file dir } mounton;" "$1/private/domain.te" \
        || { printf "FAIL S50 the proc_type mounton neverallow is not the platform line (a carveout edited it)\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:dir create_dir_perms;" "$te" \
        || { printf "FAIL S11 the folders of the home cannot be removed or renamed\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:file { create_file_perms map };" "$te" \
        || { printf "FAIL S12 no file of the home can be created or read\n"; failed=1; }
    grep -qxF "typeattribute pc_containerd mlstrustedsubject;" "$te" \
        || { printf "FAIL S13 the files the Android apps left in the home carry categories the daemon cannot read\n"; failed=1; }
    grep -qxF "net_domain(pc_containerd)" "$te" \
        || { printf "FAIL S14 the containers have no network socket (apk cannot install anything)\n"; failed=1; }
    grep -qxF "allow pc_containerd devpts:chr_file lock;" "$te" \
        || { printf "FAIL S16 the pty manager cannot lock the pty slave (sudo: unable to allocate pty)\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_linux_data_file:lnk_file rename;" "$te" \
        || { printf "FAIL S17 apk cannot rename its package symlinks\n"; failed=1; }
    grep -qxF "allow pc_containerd system_app:unix_stream_socket connectto;" "$te" \
        || { printf "FAIL S18 no graphical app can join the compositor's wayland socket\n"; failed=1; }
    grep -qxF "allow pc_containerd media_rw_data_file:file link;" "$te" \
        || { printf "FAIL S19 the fontconfig caches cannot be replaced atomically\n"; failed=1; }
    grep -qxF "allowxperm pc_containerd media_rw_data_file:file ioctl 0x5413;" "$te" \
        || { printf "FAIL S20 the fontconfig file probe carries TIOCGWINSZ (0x5413)\n"; failed=1; }
    grep -qxF "allowxperm pc_containerd pc_linux_data_file:file ioctl 0x5413;" "$te" \
        || { printf "FAIL S21 the files of the trees carry no 0x5413 probe (apk, treescan, addgroup, sudo)\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_containerd:fifo_file ioctl;" "$te" \
        || { printf "FAIL S22 the daemon's own pipes carry no ioctl\n"; failed=1; }
    grep -qxF "allowxperm pc_containerd pc_containerd:fifo_file ioctl 0x5413;" "$te" \
        || { printf "FAIL S23 the daemon's own pipes carry TIOCGWINSZ (0x5413)\n"; failed=1; }
    grep -qxF "allow pc_containerd pc_linux_data_file:chr_file unlink;" "$te" \
        || { printf "FAIL S24 the device nodes a failed delete left behind cannot be removed\n"; failed=1; }
    grep -qxF "allow pc_containerd self:process execmem;" "$te" \
        || { printf "FAIL S25 the QML engines of the graphical apps cannot run their JIT\n"; failed=1; }
    if grep -qxF "allow pc_containerd pc_containerd:file execmod;" "$te"; then
        printf "FAIL S25 the file-class execmod grant answers the wrong type (memfd:JITCode is tmpfs)\n"
        failed=1
    fi
    grep -qxF "allow pc_containerd gpu_device:dir { getattr open read };" "$te" \
        || { printf "FAIL S26 the render node walk cannot list /dev/dri\n"; failed=1; }
    grep -qxF "allow pc_containerd appdomain_tmpfs:file { read write map };" "$te" \
        || { printf "FAIL S27 the compositor's keymap memfd cannot be read, written or mapped\n"; failed=1; }
    grep -qxF "allow pc_containerd usermodehelper:file { open read getattr };" "$te" \
        || { printf "FAIL S28 Qt cannot read or stat core_pattern for its crash handler\n"; failed=1; }
    grep -qxF "type proc_kernel_overflow, fs_type, proc_type;" "$te" \
        || { printf "FAIL S29 the overflowuid and overflowgid files carry no type of their own\n"; failed=1; }
    grep -qxF "allow pc_containerd proc_kernel_overflow:file { open read };" "$te" \
        || { printf "FAIL S30 bwrap cannot read the user-namespace defaults\n"; failed=1; }
    if grep -Eq "^permissive pc_containerd;$" "$te"; then
        printf "FAIL S7 the daemon stayed permissive (no permissive statement)\n"
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "ok S1 the pty master carries TIOCSPTLCK, TIOCGPTPEER, TIOCGPTN and TCXONC (allowxperm)"
    printf "%s\n" "ok S2 the container start chroots in its real namespaces"
    printf "%s\n" "ok S3 the open shell chroots inside the user namespace"
    printf "%s\n" "ok S4 the own home is made on the person's storage"
    printf "%s\n" "ok S5 the removable volume walk searches the mount folder"
    printf "%s\n" "ok S6 the gamepad probe asks the event node (EVIOCGBIT(EV_KEY), the one computed ioctl)"
    printf "%s\n" "ok S7 the daemon stays enforced (no permissive statement)"
    printf "%s\n" "ok S8 allow pc_containerd tmpfs:dir create_dir_perms"
    printf "%s\n" "ok S9 allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms"
    printf "%s\n" "ok S10 allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms"
    printf "%s\n" "ok S11 allow pc_containerd media_rw_data_file:dir create_dir_perms"
    printf "%s\n" "ok S12 allow pc_containerd media_rw_data_file:file { create_file_perms map }"
    printf "%s\n" "ok S13 typeattribute pc_containerd mlstrustedsubject"
    printf "%s\n" "ok S14 net_domain(pc_containerd)"
    printf "%s\n" "ok S16 allow pc_containerd devpts:chr_file lock"
    printf "%s\n" "ok S17 allow pc_containerd pc_linux_data_file:lnk_file rename"
    printf "%s\n" "ok S18 allow pc_containerd system_app:unix_stream_socket connectto"
    printf "%s\n" "ok S19 allow pc_containerd media_rw_data_file:file link"
    printf "%s\n" "ok S20 allowxperm pc_containerd media_rw_data_file:file ioctl 0x5413"
    printf "%s\n" "ok S21 allowxperm pc_containerd pc_linux_data_file:file ioctl 0x5413"
    printf "%s\n" "ok S22 allow pc_containerd pc_containerd:fifo_file ioctl"
    printf "%s\n" "ok S23 allowxperm pc_containerd pc_containerd:fifo_file ioctl 0x5413"
    printf "%s\n" "ok S24 allow pc_containerd pc_linux_data_file:chr_file unlink"
    printf "%s\n" "ok S25 allow pc_containerd self:process execmem, no file-class execmod grant"
    printf "%s\n" "ok S26 allow pc_containerd gpu_device:dir { getattr open read }"
    printf "%s\n" "ok S27 allow pc_containerd appdomain_tmpfs:file { read write map }"
    printf "%s\n" "ok S28 allow pc_containerd usermodehelper:file { open read getattr }"
    printf "%s\n" "ok S29 type proc_kernel_overflow, fs_type, proc_type"
    printf "%s\n" "ok S30 allow pc_containerd proc_kernel_overflow:file { open read }"
    printf "%s\n" "ok S31 genfscon proc /sys/kernel/overflowuid -> proc_kernel_overflow"
    printf "%s\n" "ok S32 genfscon proc /sys/kernel/overflowgid -> proc_kernel_overflow"
    printf "%s\n" "ok S33 allow pc_containerd self:cap_userns setpcap"
    printf "%s\n" "ok S34 genfsline /dev/dri -> gpu_device (private file_contexts)"
    printf "%s\n" "ok S35 the gpu_device label of /dev/dri sits in the file-contexts test data"
    printf "%s\n" "ok S36 allow pc_containerd proc_stat:file { open read }"
    printf "%s\n" "ok S37 allow pc_containerd media_rw_data_file:dir mounton"
    printf "%s\n" "ok S38 allow pc_containerd { media_rw_data_file pc_linux_data_file }:chr_file create"
    printf "%s\n" "ok S39 allow pc_containerd pc_linux_data_file:dir reparent"
    printf "%s\n" "ok S40 allow pc_containerd proc_uptime:file { open read }"
    printf "%s\n" "ok S41 no proc:dir mounton grant (the fresh proc mounts on tmpfs or tree dirs the grants cover)"
    printf "%s\n" "ok S42 allow pc_containerd proc:filesystem mount"
    printf "%s\n" "ok S43 allow pc_containerd media_rw_data_file:lnk_file create"
    printf "%s\n" "ok S44 allow pc_containerd audio_device:dir read"
    printf "%s\n" "ok S45 allowxperm pc_containerd tmpfs:file ioctl 0x5413"
    printf "%s\n" "ok S46 type nsfs, fs_type"
    printf "%s\n" "ok S47 allow pc_containerd nsfs:file getattr"
    printf "%s\n" "ok S48 genfscon nsfs / -> nsfs"
    printf "%s\n" "ok S51 allow pc_containerd nsfs:file { open read }"
    printf "%s\n" "ok S49 the proc mounton neverallow is the platform line (no carveout)"
    printf "%s\n" "ok S50 the proc_type mounton neverallow is the platform line (no carveout)"
    printf "%s\n" "50 checks, 0 failed"
}

prepare_platform "$work/platform"
out=$(checks "$work/platform") || { printf "%s\n" "$out" >&2; die "a check fails on the patched platform policy"; }
grep -Eq "^50 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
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
redf() { # <label> <id> <file> <sed expression>: the copy's other platform file is mutated
    local label=$1 want=$2 file=$3 expression=$4 copy out status=0
    copy="$work/$label"
    prepare_platform "$copy"
    sed -i "$expression" "$copy/$file"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<<"$out" || die "$label: $want did not go red: $(printf "%s\n" "$out" | grep ^FAIL | head -n 3)"
    [ "$(printf "%s\n" "$out" | grep -c "^FAIL ")" = 1 ] \
        || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-allowxperm S1 "/^allowxperm pc_containerd devpts:chr_file ioctl { 0x40045431 0x80005441 0x80045430 0x540a };$/d"
red no-real-chroot S2 "/^allow pc_containerd self:capability sys_chroot;$/d"
red no-userns-chroot S3 "/^allow pc_containerd self:cap_userns sys_chroot;$/d"
red no-own-home S4 "/^allow pc_containerd media_rw_data_file:dir { write add_name create setattr };$/d"
red no-volume-search S5 "/^allow pc_containerd mnt_media_rw_file:dir search;$/d"
red no-event-read S6 "/^allow pc_containerd input_device:chr_file { open read ioctl };$/d"
red no-event-xperm S6 "s/^allowxperm pc_containerd input_device:chr_file ioctl 0x80604521;$/allowxperm pc_containerd input_device:chr_file ioctl 0x80604522;/"
red key-read-back S6 '$ a\allow pc_containerd sysfs:file { open read };'
redf coredomain-carveout-back S6 private/coredomain.te '$ a\        -pc_containerd # the gamepad read of the input devices capabilities/key'
red no-own-tmpfs-dirs S8 "/^allow pc_containerd tmpfs:dir create_dir_perms;$/d"
red no-own-tmpfs-files S9 "/^allow pc_containerd tmpfs:{ file lnk_file sock_file fifo_file } create_file_perms;$/d"
red no-tree-pipes S10 "/^allow pc_containerd pc_linux_data_file:{ sock_file fifo_file } create_file_perms;$/d"
red no-home-dirs S11 "/^allow pc_containerd media_rw_data_file:dir create_dir_perms;$/d"
red no-home-files S12 "/^allow pc_containerd media_rw_data_file:file { create_file_perms map };$/d"
red no-home-categories S13 "/^typeattribute pc_containerd mlstrustedsubject;$/d"
red no-pts-lock S16 "/^allow pc_containerd devpts:chr_file lock;$/d"
red no-lnk-rename S17 "/^allow pc_containerd pc_linux_data_file:lnk_file rename;$/d"
red no-wayland-connect S18 "/^allow pc_containerd system_app:unix_stream_socket connectto;$/d"
red no-fc-link S19 "/^allow pc_containerd media_rw_data_file:file link;$/d"
red no-fc-ioctl S20 "/^allowxperm pc_containerd media_rw_data_file:file ioctl 0x5413;$/d"
red no-file-ioctl S21 "/^allowxperm pc_containerd pc_linux_data_file:file ioctl 0x5413;$/d"
red no-pipe-ioctl S22 "/^allow pc_containerd pc_containerd:fifo_file ioctl;$/d"
red no-pipe-xperm S23 "/^allowxperm pc_containerd pc_containerd:fifo_file ioctl 0x5413;$/d"
red no-jit-execmem S25 "/^allow pc_containerd self:process execmem;$/d"
red jit-execmod-back S25 '$ a\allow pc_containerd pc_containerd:file execmod;'
red no-dri-dir S26 "/^allow pc_containerd gpu_device:dir { getattr open read };$/d"
red no-keymap-memfd S27 "/^allow pc_containerd appdomain_tmpfs:file { read write map };$/d"
red no-core-pattern S28 "/^allow pc_containerd usermodehelper:file { open read getattr };$/d"
red no-overflow-type S29 "/^type proc_kernel_overflow, fs_type, proc_type;$/d"
red no-overflow-read S30 "/^allow pc_containerd proc_kernel_overflow:file { open read };$/d"
redf no-overflowuid-label S31 private/genfs_contexts "/^genfscon proc \/sys\/kernel\/overflowuid u:object_r:proc_kernel_overflow:s0$/d"
redf no-overflowgid-label S32 private/genfs_contexts "/^genfscon proc \/sys\/kernel\/overflowgid u:object_r:proc_kernel_overflow:s0$/d"
red no-setpcap S33 "/^allow pc_containerd self:cap_userns setpcap;$/d"
redf no-dri-label S34 private/file_contexts "/^\/dev\/dri[[:space:]][[:space:]]*u:object_r:gpu_device:s0$/d"
redf no-dri-testdata S35 contexts/file_contexts_test_data "/^\/dev\/dri[[:space:]][[:space:]]*gpu_device$/d"
red no-proc-stat S36 "/^allow pc_containerd proc_stat:file { open read };$/d"
red no-mounton S37 "/^allow pc_containerd media_rw_data_file:dir mounton;$/d"
red no-whiteout S38 "/^allow pc_containerd { media_rw_data_file pc_linux_data_file }:chr_file create;$/d"
red no-reparent S39 "/^allow pc_containerd pc_linux_data_file:dir reparent;$/d"
red no-uptime S40 "/^allow pc_containerd proc_uptime:file { open read };$/d"
red proc-mounton-back S41 '$ a\allow pc_containerd proc:dir mounton;'
red no-proc-fsmount S42 "/^allow pc_containerd proc:filesystem mount;$/d"
red no-rootfs-symlink S43 "/^allow pc_containerd media_rw_data_file:lnk_file create;$/d"
red no-snd-walk S44 "/^allow pc_containerd audio_device:dir read;$/d"
red no-tmpfs-winsz S45 "/^allowxperm pc_containerd tmpfs:file ioctl 0x5413;$/d"
red no-nsfs-type S46 "/^type nsfs, fs_type;$/d"
red no-nsfs-getattr S47 "/^allow pc_containerd nsfs:file getattr;$/d"
redf no-nsfs-label S48 private/genfs_contexts "/^genfscon nsfs \/ u:object_r:nsfs:s0$/d"
red no-nsfs-read S51 "/^allow pc_containerd nsfs:file { open read };$/d"
redf mounton-carveout-back S49 private/domain.te "/^neverallow { domain -dexopt_chroot_setup -init } proc:{ file dir } mounton;$/s/-init }/-init -pc_containerd }/"
redf zygote-carveout-back S50 private/domain.te "/^neverallow { domain -dexopt_chroot_setup -init -zygote } proc_type:{ file dir } mounton;$/s/-init -zygote }/-init -zygote -pc_containerd }/"
red no-chr-unlink S24 "/^allow pc_containerd pc_linux_data_file:chr_file unlink;$/d"
red no-network S14 "/^net_domain(pc_containerd)$/d"
red permissive-back S7 '$ a\permissive pc_containerd;'

# The neverallow guard: every neverallow statement and every define() macro
# body of the composed platform policy is the pin's, the six documented
# exemptions of 0001 (L18) apart (tests/l66/neverallow_guard.py).
guard() { python3 -I "$root/modules/linux/tests/l66/neverallow_guard.py" "$1" "$cachedir/pin-sepolicy" "$root/modules/linux/tests/l66/neverallow-exemptions.txt"; }
guard "$work/platform" \
    || die "the platform patches edit the platform's neverallows beyond the documented exemptions"
printf "%s\n" "guard: the neverallow statements of the composed policy are the pin's, the six documented exemptions apart"
# its reds: a fresh carveout, and a removed neverallow, each refused alone.
gcopy="$work/guard-carveout"
prepare_platform "$gcopy"
sed -i 's/^neverallow { domain -init } usermodehelper:file { append write };$/neverallow { domain -init -pc_containerd } usermodehelper:file { append write };/' "$gcopy/private/domain.te"
if guard "$gcopy" >/dev/null 2>&1; then die "the guard stayed green on a fresh neverallow carveout"; fi
printf "%s\n" "red guard: a fresh neverallow carveout of another domain"
gcopy="$work/guard-removal"
prepare_platform "$gcopy"
sed -i '/^neverallow { domain -init } usermodehelper:file { append write };$/d' "$gcopy/private/domain.te"
if guard "$gcopy" >/dev/null 2>&1; then die "the guard stayed green on a removed neverallow"; fi
printf "%s\n" "red guard: a removed neverallow line"

# The id-mapped home carries a project map: f2fs resolves the project of a new file through the mount's
# namespace and answers EINVAL without one (console 156ea02, ROM a102494).
grep -qF 'write_proc_file(pid, "projid_map", "0 0 1' "$root"/modules/linux/patches/PcTerminal/*.patch \
    || die "S15 no file of the home can be created: the mount namespace has no project map"
printf "%s\n" "ok S15 the storage mount namespace maps the default project"

# The layout of every platform patch set, through the tool itself.
python3 "$root/tools/platform_patches.py" check \
    || die "the platform patch layout failed"

printf "%s\n" "l66 tests passed"
