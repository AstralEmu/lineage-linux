#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L18: the enforcing policy of pc-containerd. The platform patch
# enforcing policy, 0002 flow grants, 0003 start denials, 0004 the GPU
# device grants (L55)) apply to the
# pinned platform policy and the patched policy compiles with its neverallows
# on; the pin patch 0015 empties the
# system_ext declaration that the platform can no longer carry. The same
# compile keeps refusing every shape the stack does not use, and the six
# neverallow exemptions stay named on the one domain alone. The pins come from
# the network. Needs an upstream SELinuxProject checkpolicy (CHECKPOLICY or on
# the PATH); without one the test fails.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$root/modules/linux/tests/l18
work=$(mktemp -d "${TMPDIR:-/tmp}/l18-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
cachedir=${L18_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l18}

# fetch_pin <dir> <url> <commit>: a disposable checkout of exactly that commit.
fetch_pin() {
    local dir=$1 url=$2 commit=$3
    if ! git -C "$dir" cat-file -e "$commit^{commit}" 2>/dev/null; then
        mkdir -p "$dir"
        git -C "$dir" init -q
        git -C "$dir" fetch -q --depth 1 "$url" "$commit"
    fi
    git init -q "$4"
    git -C "$4" fetch -q --depth 1 "$dir" "$commit"
    git -C "$4" checkout -q FETCH_HEAD
}

read -r url commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die 'the contract has no PcTerminal pin'

# A given, installed or locally built upstream checkpolicy. No compile, no pass.
checkpolicy=${CHECKPOLICY:-$(command -v checkpolicy || printf %s "$cachedir/selinux/checkpolicy/checkpolicy")}
[ -x "$checkpolicy" ] || die "no checkpolicy at $checkpolicy: install it or set CHECKPOLICY"

fetch_pin "$cachedir/pin-PcTerminal" "$url" "$commit" "$work/pcterminal"
for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
    git -C "$work/pcterminal" apply --check "$patch" \
        || die "$(basename "$patch") does not apply to the pin"
    git -C "$work/pcterminal" apply "$patch"
done
# The system_ext declaration is emptied: the domain lives on the platform now.
if grep -Eq '^type ' "$work/pcterminal/containerd/sepolicy/private/pc_containerd.te"; then
    die 'the pin te still declares the domain'
fi
# The file contexts of the daemon stay in the module.
grep -Fq 'pc-containerd    u:object_r:pc_containerd_exec:s0' \
    "$work/pcterminal/containerd/sepolicy/private/file_contexts" \
    || die 'the daemon lost its file_contexts'

# The platform patch applies to the pinned platform policy.
fetch_pin "$cachedir/pin-sepolicy" https://github.com/LineageOS/android_system_sepolicy \
    50f04a0f2c10954c74fb4df1947db338332430d8 "$work/sepolicy"
for patch in "$root"/modules/linux/platform-patches/*.patch; do
    git -C "$work/sepolicy" apply --check "$patch" \
        || die "$(basename "$patch") does not apply to the pinned platform policy"
    git -C "$work/sepolicy" apply "$patch"
done

te=$work/sepolicy/private/pc_containerd.te
# The static contract of the domain: nothing the platform would refuse beyond
# the six named lines, and every refused route still untouched.
rules=$(grep -v '^[[:space:]]*#' "$te")
absent() { if grep -Eq -- "$1" <<<"$rules"; then die "$2"; fi; }
present() { grep -Fq -- "$1" <<<"$rules" || die "$2"; }
absent '^[[:space:]]*permissive[[:space:]]' 'the policy declares a permissive domain'
absent 'entrypoint' 'the policy asks for an entrypoint'
absent 'relabelto\|relabelfrom' 'the policy asks for a superblock relabel'
# dac_override: the booted container asks for it (cfaedd4, 2026-12-26: its
# capability denied in every fresh window once a container runs, the daemon's
# own "tmpmounts: permission denied" mkdir among them); dac_read_search alone
# misses its writes and removes.
present 'self:capability { chown dac_override dac_read_search fowner fsetid setuid setgid sys_admin sys_ptrace };' \
    'the policy lost the evidence-backed dac_override'
absent 'setfscreate\|setcurrent\|dyntransition\|type_transition' \
    'the policy asks for a domain change the stack does not use'
present 'init_daemon_domain(pc_containerd)' 'the daemon is not an init daemon domain'
present ':filesystem { mount remount };' 'the policy lost the container mount plan'
# ROM 2e88659, enforcing: without it pivot_root fails on the detach of the old root; the stat of the
# sound and FUSE nodes hides them from the container.
present 'allow pc_containerd labeledfs:filesystem unmount;' \
    'the policy lost the detach of the old root'
present 'allow pc_containerd audio_device:dir getattr;' 'the policy lost the sound node getattr'
present 'allow pc_containerd fuse_device:chr_file getattr;' 'the policy lost the FUSE node getattr'
# Denials of the permissive start of the same ROM that 0005 did not carry over.
present 'allow pc_containerd mnt_media_rw_file:dir { open read lock };' 'the policy lost the removable volume walk'
present 'allow pc_containerd sysfs:dir { open read };' 'the policy lost the input class listing'
present 'allow pc_containerd pc_wayland_data_file:fifo_file create;' 'the policy lost the session FIFO creation'
present 'allow pc_containerd self:file ioctl;' 'the policy lost the tty probe of its own proc files'
present 'execute execute_no_trans' 'the policy lost the /data execution'
present 'cap_userns' 'the policy lost the user namespace capabilities'
present '{ block_device vold_device }:blk_file getattr;' \
    'the policy lost the device node clone getattr'
present 'usb_device:chr_file getattr;' \
    'the policy lost the input node clone getattr'
# The enforcing boot of the runtime (ROM 241e684, 0003): the chown walk's
# fsetid, the lchown setattr of the trees' symlinks, the container-root
# mounton, the read of the Android user list and the init stat of the
# trees' device nodes.
present 'pc_linux_data_file:lnk_file { create getattr read unlink setattr };' \
    'the policy lost the symlink lchown'
present '{ pc_linux_data_file pc_wayland_data_file rootfs tmpfs }:dir mounton;' \
    'the policy lost the container-root mounton'
present 'packages_list_file:file { getattr open read };' \
    'the policy lost the Android user list read'
present 'allow init pc_linux_data_file:chr_file getattr;' \
    'the policy lost the boot stat of the container trees device nodes'
# The container start of ROM 2e88659 (console 156ea02, 2026-12-28, 0005): the
# DAC work inside the user namespace, the rootfs hard links, the cgroup2 mount
# point and the container's own /dev built on its tmpfs.
present 'self:cap_userns { dac_override dac_read_search };' \
    'the policy lost the user namespace DAC capabilities'
present 'pc_linux_data_file:file link;' 'the policy lost the rootfs hard links'
present 'cgroup_v2:dir mounton;' 'the policy lost the cgroup2 mount point'
present 'tmpfs:dir { add_name create setattr };' 'the policy lost the container /dev folders'
present 'tmpfs:file { create write open };' 'the policy lost the container /dev nodes'
present 'tmpfs:lnk_file { create getattr read };' 'the policy lost the container /dev links'
[ "$(grep -c 'blk_file' "$te")" = 1 ] \
    || die 'the policy grants more than getattr on block devices'

# The six neverallow exemptions name the one domain only, at the indent
# each set uses.
[ "$(grep -c '^    -pc_containerd' "$work/sepolicy/private/domain.te")" = 2 ] \
    || die 'the four-space neverallow exemptions are not two'
[ "$(grep -c '^  -pc_containerd' "$work/sepolicy/private/domain.te")" = 2 ] \
    || die 'the two-space neverallow exemptions are not two'
[ "$(grep -c '^  pc_containerd #' "$work/sepolicy/private/domain.te")" = 2 ] \
    || die 'the two DAC complements are missing'
[ "$(grep -c 'pc_containerd' "$work/sepolicy/private/domain.te")" = 6 ] \
    || die 'domain.te names the domain outside the six exemption lines'

# The layout of every platform patch set, through the tool itself (it imports
# its siblings from its directory, so no isolated interpreter here).
python3 "$root/tools/platform_patches.py" check || die 'the platform patch layout failed'

# compile <name> <extra private dir>: assemble and run checkpolicy; neverallows on.
compile() {
    bash "$here/build.sh" "$1" "$work/$2.conf" ${3:+"$3"} >/dev/null 2>"$work/$2.m4"
    python3 -I "$here/strip_xperm_l18.py" "$work/$2.conf" 2>"$work/$2.strip"
    "$checkpolicy" -M -c 30 -o "$work/$2.bin" "$work/$2.conf" >"$work/$2.log" 2>&1
}

# nominal: the enforced policy compiles against the platform, every neverallow
# on and none of them lifted but the six lines.
compile "$work/sepolicy" final \
    || { tail -20 "$work/final.log" >&2; die 'the enforcing policy does not compile'; }

# error: the refusal shapes still fail against the PATCHED platform: the
# exemptions name one domain, every probe type is refused as before.
mkdir "$work/shapes"
cp "$here/shapes-refusals.te" "$work/shapes/pc_refusals.te"
if compile "$work/sepolicy" shapes "$work/shapes"; then
    die 'the refusal shapes compiled: a closed route is open'
fi

# refused <allow fragment> <platform file of the neverallow>
refused() {
    local lines
    lines=$(grep -F "violated by allow $1" "$work/shapes.log") || die "not refused: $1"
    grep -Fq "/$2 " <<<"$lines" || die "not refused by $2: $1"
}
refused 'pc_probe_app pc_probe_app:cap_userns' private/app.te
refused 'pc_probe_setcon pc_probe_target:process { dyntransition };' private/domain.te
refused 'pc_probe_nonapp pc_linux_data_file:file { execute };' private/domain.te
refused 'pc_probe_entry pc_linux_data_file:file { entrypoint };' private/domain.te
refused 'app_zygote pc_linux_data_file:file { execute_no_trans };' private/app_zygote.te
refused 'isolated_app pc_linux_data_file:file { execute execute_no_trans };' private/app.te
refused 'pc_probe_mount cgroup_v2:filesystem { mount };' private/domain.te
refused 'pc_probe_kvm kvm_device:chr_file { getattr };' private/crosvm.te
refused 'pc_probe_kvm block_device:blk_file' private/domain.te
refused 'pc_probe_ptr pc_probe_ptr:capability { sys_ptrace };' private/domain.te
refused 'pc_probe_dac pc_probe_dac:capability { dac_read_search };' private/domain.te
refused 'pc_probe_daco pc_probe_daco:capability { dac_override };' private/domain.te

# edge: the zygote-entry shape the platform still allows keeps compiling (the
# retained lead of the refusals work, untouched by the patch).
mkdir "$work/open"
cp "$here/shapes-open.te" "$work/open/"
compile "$work/sepolicy" open "$work/open" \
    || { tail -20 "$work/open.log" >&2; die 'the statically open zygote shape does not compile'; }

echo 'l18 tests passed'
