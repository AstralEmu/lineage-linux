#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L40: the pty master fd of the exec reply reaches the terminal app.
#
# The exec reply of pc-containerd hands the pty master (a devpts file) to PcTerminal by
# SCM_RIGHTS. The LocalSocket receive has room for the fd (CMSG_SPACE(64) in libbase
# ReceiveFileDescriptorVector); the kernel still truncates the control message when the
# receiving domain may not use the fd, and PcTerminal then reports the daemon as
# unreachable (the libbase line: control message was truncated when receiving file
# descriptors).
#
# Under the enforced platform policy (L18) the domain lives on the platform copy and the
# pin declaration is emptied by the last pin patch, so the anchors are checked on the
# platform policy after the module's platform patches: the pty fd and daemon fd grants
# (0002), the socket grant (0001) and, since the runtime is enforced, the absence of a
# permissive statement. Every check is proven to bite by mutating one anchor of a copied
# checkout. Nothing here starts a container or a device.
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
sepolicy=${cache}/sepolicy
sepolicy_pin=50f04a0f2c10954c74fb4df1947db338332430d8
for fetch in "$terminal_url|$terminal_pin|$checkout" "https://github.com/LineageOS/android_system_sepolicy|$sepolicy_pin|$sepolicy"; do
    IFS='|' read -r url want dir <<< "$fetch"
    if [ ! -d "${dir}/.git" ]; then
        mkdir -p "$dir"
        git -C "$dir" init -q
        git -C "$dir" fetch -q --depth 1 "$url" "$want"
        git -C "$dir" checkout -q FETCH_HEAD
    fi
    [ "$(git -C "$dir" rev-parse HEAD)" = "$want" ] || die "$dir is not at the pin $want"
    [ -z "$(git -C "$dir" status --porcelain)" ] || die "$dir: the pin checkout is modified"
done

prepare_pin() { # <destination>: the PcTerminal pin with the module patch set applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$checkout" "$dest"
    for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
        git -C "$dest" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

prepare_platform() { # <destination>: the platform pin with the module's platform patches applied
    local dest=$1 patch
    rm -rf "$dest"
    cp -a "$sepolicy" "$dest"
    for patch in "$root"/modules/linux/platform-patches/*.patch; do
        git -C "$dest" apply --check "$patch" || die "the platform patch ${patch##*/} no longer applies to its pin"
        git -C "$dest" apply "$patch"
    done
}

checks() { # <target>: the four policy anchors of the pty fd handover, on the platform copy
    local te="$1/private/pc_containerd.te" failed=0
    [ -f "$te" ] || die "the pty policy file is missing"
    grep -Eq "^allow system_app devpts:fd use;$" "$te" \
        || { printf "FAIL S1 the system app may not receive the pty fd (devpts:fd use is absent)\n"; failed=1; }
    grep -Eq "^unix_socket_connect\(system_app, pc_containerd, pc_containerd\)$" "$te" \
        || { printf "FAIL S2 the daemon socket grant was dropped\n"; failed=1; }
    if grep -Eq "^permissive pc_containerd;$" "$te"; then
        printf "FAIL S3 the daemon stayed permissive (the enforced policy carries no permissive statement)\n"
        failed=1
    fi
    grep -Eq "^allow system_app pc_containerd:fd use;$" "$te" \
        || { printf "FAIL S4 the system app may not receive the daemon fds (pc_containerd:fd use is absent)\n"; failed=1; }
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "ok S1 the system app receives the pty fd (devpts:fd use)"
    printf "%s\n" "ok S2 the daemon socket grant stands"
    printf "%s\n" "ok S3 the daemon stays enforced (no permissive statement)"
    printf "%s\n" "ok S4 the system app receives the daemon fds (pc_containerd:fd use)"
    printf "%s\n" "4 checks, 0 failed"
}

# ---- the patched pins ---------------------------------------------------------
prepare_pin "$work/patched-pin"
printf "pin: PcTerminal %s\n" "$terminal_pin"
prepare_platform "$work/patched-platform"
out=$(checks "$work/patched-platform") || { printf "%s\n" "$out" >&2; die "a check fails on the patched platform policy"; }
grep -Eq "^4 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
printf "%s\n" "$out"
printf "pin: platform sepolicy %s\n" "$sepolicy_pin"

# ---- the red runs -------------------------------------------------------------
# One anchor per check: the platform copy is mutated, and the check that guards it must
# go red, alone.
red() { # <label> <expected id> <sed expression>
    local label=$1 want=$2 expression=$3 copy out status=0
    copy="$work/$label"
    prepare_platform "$copy"
    sed -i "$expression" "$copy/private/pc_containerd.te"
    out=$(checks "$copy") 2>/dev/null || status=$?
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(printf "%s\n" "$out" | grep ^FAIL | head -n 3)"
    [ "$(printf "%s\n" "$out" | grep -c "^FAIL ")" = 1 ] || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-fd-use S1 "/^allow system_app devpts:fd use;$/d"
red no-socket S2 "/^unix_socket_connect(system_app, pc_containerd, pc_containerd)$/d"
red permissive-back S3 '$ a\permissive pc_containerd;'
red no-daemon-fd-use S4 "/^allow system_app pc_containerd:fd use;$/d"

printf "%s\n" "l40 tests passed"
