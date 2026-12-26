#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L40: the pty master fd of the exec reply reaches the terminal app.
#
# The exec reply of pc-containerd hands the pty master (a devpts file) to PcTerminal by
# SCM_RIGHTS. The LocalSocket receive has room for the fd (CMSG_SPACE(64) in libbase
# ReceiveFileDescriptorVector); the kernel still truncates the control message when the
# receiving domain may not use the fd, and PcTerminal then reports the daemon as
# unreachable (the libbase line: control message was truncated when receiving file
# descriptors). The policy grants allow system_app devpts:fd use and allow system_app
# pc_containerd:fd use in the PcTerminal patch set are what the terminal needs; this
# test pins them on the patched pin.
#
# Fetches the pinned PcTerminal (contract/interfaces.json), applies the module patch set in
# file-name order and checks the policy block; every check is proven to bite by mutating
# one anchor of a copied checkout. Nothing here starts a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l40-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }

python3 -I - "$root/contract/interfaces.json" <<'PY' > "$work/pin.env"
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
read -r terminal_url terminal_pin < "$work/pin.env"
grep -Eq "^[0-9a-f]{40}$" <<< "$terminal_pin" || die "the contract pin is not a commit"
cache=${L40_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l40}
checkout=${cache}/PcTerminal
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "$terminal_url" "$terminal_pin"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "$terminal_pin" ] || die "${checkout} is not at the pin ${terminal_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] || die "${checkout}: the pin checkout is modified"

prepare() { # <destination>: the pin with the module patch set applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$checkout" "$dest"
    for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
        git -C "$dest" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

checks() { # <target>: four policy anchors of the pty fd handover
    local te="$1/containerd/sepolicy/private/pc_containerd.te" failed=0
    [ -f "$te" ] || die "the pty policy file is missing"
    grep -Eq "^allow system_app devpts:fd use;$" "$te" \
        || { printf "FAIL S1 the system app may not receive the pty fd (devpts:fd use is absent)\n"; failed=1; }
    grep -Eq "^unix_socket_connect\(system_app, pc_containerd, pc_containerd\)$" "$te" \
        || { printf "FAIL S2 the daemon socket grant was dropped\n"; failed=1; }
    grep -Eq "^permissive pc_containerd;$" "$te" \
        || { printf "FAIL S3 the daemon is no longer permissive\n"; failed=1; }
    grep -Eq "^allow system_app pc_containerd:fd use;$" "$te" \
        || { printf "FAIL S4 the system app may not receive the daemon fds (pc_containerd:fd use is absent)\n"; failed=1; }
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "ok S1 the system app receives the pty fd (devpts:fd use)"
    printf "%s\n" "ok S2 the daemon socket grant stands"
    printf "%s\n" "ok S3 the daemon stays permissive"
    printf "%s\n" "ok S4 the system app receives the daemon fds (pc_containerd:fd use)"
    printf "%s\n" "4 checks, 0 failed"
}

# ---- the patched pin -----------------------------------------------------------------------
prepare "$work/patched"
out=$(checks "$work/patched") || { printf "%s\n" "$out" >&2; die "a check fails on the patched pin"; }
grep -Eq "^4 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
printf "%s\n" "$out"
printf "pin: PcTerminal %s\n" "$terminal_pin"

# ---- the red runs -------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must go red, alone.
red() { # <label> <expected id> <sed expression>
    local label=$1 want=$2 expression=$3 copy out status=0
    copy="$work/$label"
    prepare "$copy"
    sed -i "$expression" "$copy/containerd/sepolicy/private/pc_containerd.te"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(printf "%s\n" "$out" | grep ^FAIL | head -n 3)"
    [ "$(printf "%s\n" "$out" | grep -c "^FAIL ")" = 1 ] || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-fd-use S1 "/^allow system_app devpts:fd use;$/d"
red no-socket S2 "/^unix_socket_connect(system_app, pc_containerd, pc_containerd)$/d"
red not-permissive S3 "/^permissive pc_containerd;$/d"
red no-daemon-fd-use S4 "/^allow system_app pc_containerd:fd use;$/d"

printf "%s\n" "l40 tests passed"
