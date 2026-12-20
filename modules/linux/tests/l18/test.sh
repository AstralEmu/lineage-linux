#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L18: an enforcing CANDIDATE policy for pc-containerd (candidate-enforcing.patch) compiles against
# the unmodified platform policy (pinned system/sepolicy revision), and every route the containers
# would need is refused by a platform neverallow: one compile probe per route, each naming the
# platform file. The candidate is kept out of the module patch chain: under it the containers cannot
# start, so builds keep the permissive domain. The pins come from the network. Needs an upstream
# SELinuxProject checkpolicy (CHECKPOLICY or on PATH); without one the test fails.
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
fetch_pin "$cachedir/pin-PcTerminal" "$url" "$commit" "$work/pcterminal"
for patch in "$root"/modules/linux/patches/PcTerminal/*.patch "$here/candidate-enforcing.patch"; do
    git -C "$work/pcterminal" apply --check "$patch" || die "$(basename "$patch") does not apply to the pin"
    git -C "$work/pcterminal" apply "$patch"
done
te=$work/pcterminal/containerd/sepolicy/private/pc_containerd.te

# Static contract: the policy grants none of what the platform refuses.
rules=$work/rules.te
grep -v '^[[:space:]]*#' "$te" > "$rules"
absent() { if grep -Eq -- "$1" "$rules"; then die "$2"; fi; }
present() { grep -Fq -- "$1" "$rules" || die "$2"; }
absent '^[[:space:]]*permissive[[:space:]]' 'the policy declares a permissive domain'
absent ':filesystem' 'the policy asks for filesystem mounts'
absent 'cap_userns' 'the policy asks for user-namespace capabilities'
absent 'dyntransition' 'the policy changes domain by setcon'
absent 'entrypoint' 'the policy asks for an entrypoint'
present 'init_daemon_domain(pc_containerd)' 'the daemon is not an init daemon domain'
present 'cgroup_v2:dir' 'the daemon lost its cgroup v2 grants'
# A given, installed or locally built upstream checkpolicy. No compile, no pass.
checkpolicy=${CHECKPOLICY:-$(command -v checkpolicy || printf %s "$cachedir/selinux/checkpolicy/checkpolicy")}
[ -x "$checkpolicy" ] || die "no checkpolicy at $checkpolicy: install it or set CHECKPOLICY"

# The platform policy the refusal anchors are read from.
fetch_pin "$cachedir/pin-sepolicy" https://github.com/LineageOS/android_system_sepolicy \
    50f04a0f2c10954c74fb4df1947db338332430d8 "$work/sepolicy"

# compile <name> <extra dir>: assemble and run checkpolicy; its log is <name>.log.
compile() {
    bash "$here/build.sh" "$work/sepolicy" "$work/$1.conf" "$2"
    python3 -I "$here/strip_xperm.py" "$work/$1.conf" 2>"$work/$1.stripped"
    "$checkpolicy" -M -c 30 -o "$work/$1.bin" "$work/$1.conf" >"$work/$1.log" 2>&1
}

mkdir "$work/final" "$work/shapes"
cp "$te" "$work/final/"
compile final "$work/final" \
    || { tail -20 "$work/final.log" >&2; die 'the enforcing policy does not compile against the platform policy'; }

cp "$te" "$work/shapes/"
cp "$here/shapes-refusals.te" "$work/shapes/pc_refusals.te"
if compile shapes "$work/shapes"; then die 'the refusal shapes compiled: a closed route is open'; fi

# The statically open shape (shapes-open.te): the zygote family is the only entry the platform
# still allows into a capability-free container domain, and the compile of the shape is the proof.
# A lead, not a route: zygote does not exec payloads today (modules/linux/README.md).
mkdir "$work/open"
cp "$te" "$work/open/"
cp "$here/shapes-open.te" "$work/open/"
compile open "$work/open" || { tail -20 "$work/open.log" >&2; die 'the statically open zygote shape does not compile'; }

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
# the rootless shapes (2026-12-20): every entry but the zygote family is refused
refused 'pc_containerd pc_probe_rootless_daemon:process { transition };' private/domain.te
refused 'pc_containerd pc_probe_rootless_vendor:process { transition };' private/domain.te
refused 'pc_containerd pc_probe_rootless_vendor_exec:file { execute };' private/domain.te
refused 'pc_containerd pc_probe_rootless_vendor_exec:file { read getattr map execute open };' private/domain.te
refused 'app_zygote pc_probe_rootless_zyg:process { transition };' private/app_zygote.te
refused 'pc_containerd shell:process { transition };' private/domain.te

echo 'l18 tests passed'
