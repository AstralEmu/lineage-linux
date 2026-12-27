#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The pc-hid helper: the compile, the setup/enable/disable sequence on a fake
# configfs tree, the relay from a socket to the device file, the red run that
# proves the takeover check bites, and the compiles of the module's policy
# against the pinned platform policy. The pins come from the network; the
# checkpolicy of the compile probes is upstream SELinuxProject (CHECKPOLICY or
# on PATH, or the local l39 build), without one the test fails.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/pc-hid-test.XXXXXX") || exit 2
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }
module=$root/modules/pc-hid

# 1. Compiles, host toolchain, with the same flags the Soong build uses.
cc -std=gnu11 -O1 -Wall -Wextra -Werror -o "$work/pc-hid" "$module/overlay/pc-hid.c"

# 2. setup: the tree with the gadget, the keyboard function and the link.
# The fake tree does the kernel's half of configfs: a created gadget dir comes
# with its value files, and a created HID function with its four values.
cfg=$work/cfg
mkdir -p "$cfg"
mkvalue() { for value in "$@"; do : > "$value"; done; }
mkdir -p "$cfg/pc_hid/functions/hid.usb0" "$cfg/pc_hid/configs/c.1" \
    "$cfg/pc_hid/strings/0x409" "$cfg/pc_hid/configs/c.1/strings/0x409"
mkvalue "$cfg/pc_hid/bcdUSB" "$cfg/pc_hid/bDeviceClass" "$cfg/pc_hid/bDeviceSubClass" \
    "$cfg/pc_hid/bDeviceProtocol" "$cfg/pc_hid/idVendor" "$cfg/pc_hid/idProduct" \
    "$cfg/pc_hid/UDC" "$cfg/pc_hid/configs/c.1/MaxPower" \
    "$cfg/pc_hid/strings/0x409/manufacturer" "$cfg/pc_hid/strings/0x409/product" \
    "$cfg/pc_hid/configs/c.1/strings/0x409/configuration" \
    "$cfg/pc_hid/functions/hid.usb0/subclass" "$cfg/pc_hid/functions/hid.usb0/protocol" \
    "$cfg/pc_hid/functions/hid.usb0/report_length" "$cfg/pc_hid/functions/hid.usb0/report_desc"
PC_HID_CONFIGFS=$cfg "$work/pc-hid" setup
g=$cfg/pc_hid
[ -d "$g/configs/c.1" ] || die 'setup made no configuration'
[ -d "$g/functions/hid.usb0" ] || die 'setup made no HID function'
[ -L "$g/configs/c.1/f1" ] || die 'setup did not put the function in the configuration'
[ "$(readlink "$g/configs/c.1/f1")" = "$g/functions/hid.usb0" ] \
    || die "setup wrote the wrong function link: $(readlink "$g/configs/c.1/f1")"
[ "$(cat "$g/functions/hid.usb0/report_length")" = 8 ] || die 'the keyboard reports are 8 bytes'
python3 - "$g/functions/hid.usb0/report_desc" <<'PY'
import sys
desc = open(sys.argv[1], "rb").read()
assert desc == bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7,
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
    0x75, 0x08, 0x81, 0x03, 0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
    0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
]), "the keyboard descriptor is not the standard boot keyboard"
PY
[ -f "$g/UDC" ] && udc_after_setup=$(cat "$g/UDC")
udc_after_setup=${udc_after_setup:-}
[ -z "$udc_after_setup" ] || die 'setup bound the controller: it must not'
has "$module/overlay/pc-hid.rc" 'disabled' 'pc-hid.rc (nothing binds at boot)'

# 3. enable: the controller moves from the ROM gadget to pc_hid, recorded; the
#    disable gives it back and forgets the record.
udc=$work/udc
mkdir -p "$udc"
printf 'a600000.dwc3' > "$udc/a600000.dwc3"
mkdir -p "$cfg/g1"
printf 'a600000.dwc3' > "$cfg/g1/UDC"
state=$work/state
export PC_HID_CONFIGFS=$cfg PC_HID_UDC_DIR=$udc PC_HID_STATE=$state
"$work/pc-hid" enable > "$work/enable.log" 2>&1 || die "enable failed: $(cat "$work/enable.log")"
has "$work/enable.log" 'g1 freed to take a600000.dwc3' 'enable (the previous holder is freed and logged)'
[ "$(cat "$state")" = "$(printf 'udc=a600000.dwc3\ngadget=g1\n')" ] || die "the record: $(cat "$state")"
[ "$(cat "$g/UDC")" = 'a600000.dwc3' ] || die 'enable did not bind the gadget'
"$work/pc-hid" disable
[ "$(cat "$cfg/g1/UDC")" = 'a600000.dwc3' ] || die 'disable did not give the controller back'
# The own gadget being unbound is the kernel's answer to the zero-byte write;
# the restore above is the helper's half of the same stop.
[ ! -e "$state" ] || die 'disable kept the record'

# 4. The relay: a socket client, exact reports, and the stop that undoes.
hidg=$work/dev/hidg0
mkdir -p "$work/dev"
[ "$(cat "$g/functions/hid.usb0/report_length")" = 8 ] || die 'the keyboard reports are 8 bytes'
printf '' > "$hidg"
export PC_HID_HIDG=$hidg
python3 - "$work/pc-hid" <<'PY'
import atexit
import os, signal, socket, subprocess, sys, time
exe = sys.argv[1]
hidg = os.environ["PC_HID_HIDG"]
bound = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
bound.bind(exe + ".sock")
bound.listen(1)
env = dict(os.environ, ANDROID_SOCKET_pc_hid=str(bound.fileno()))
proc = subprocess.Popen([exe, "relay"], env=env, pass_fds=[bound.fileno()],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
atexit.register(lambda: proc.poll() is None and proc.kill()) # the helper never outlives the test
for _ in range(200):
    if os.path.exists(exe + ".sock") and bound.fileno():
        break
    time.sleep(0.02)
client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
for _ in range(200):
    try:
        client.connect(exe + ".sock")
        break
    except (ConnectionRefusedError, FileNotFoundError):
        time.sleep(0.02)
else:
    raise SystemExit("the relay does not accept")
client.sendall(b"modifier")          # 8 bytes, one report
time.sleep(0.2)
client.sendall(b"port2")              # a partial report waits
time.sleep(0.2)
client.sendall(b"x!1")                # its end: one more report
# The fake device file keeps everything the relay writes; the wait is bounded.
got = b""
for _ in range(200):
    with open(hidg, "rb") as f:
        got = f.read()
    if got == b"modifier" + b"port2x!1":
        break
    time.sleep(0.02)
assert got == b"modifier" + b"port2x!1", f"the device file: {got!r}"
client.close()
proc.send_signal(signal.SIGTERM)
assert proc.wait(timeout=10) == 0, "the relay did not stop cleanly"
PY
[ ! -e "$state" ] || die 'a stop left the record behind'

# 5. Red: without the free of the previous holder the takeover record changes:
#    the check must tell a takeover that leaves the ROM gadget holding the
#    controller from one that frees it first.
red=$work/broken.c
python3 - "$module/overlay/pc-hid.c" "$red" <<'PY'
import sys
src = open(sys.argv[1]).read()
# drop the free of the previous holder: the takeover then leaves it bound
free = "\tif (strcmp(bound, \"-\")) {\n\t\tfree_gadget(bound);\n\t\tprintf(\"pc-hid: %s freed to take %s\\n\", bound, udc);\n\t}\n"
broken = src.replace(free, "")
assert broken != src, "the takeover free is not where the red test looks"
open(sys.argv[2], "w").write(broken)
PY
cc -std=gnu11 -O1 -w -o "$work/pc-hid-red" "$red" || die 'the broken copy does not compile'
printf 'a600000.dwc3' > "$cfg/g1/UDC"
PC_HID_STATE="$work/state2" "$work/pc-hid-red" enable > "$work/red.log" 2>&1 \
    || die "the broken copy failed for another reason: $(cat "$work/red.log")"
if grep -q 'g1 freed to take' "$work/red.log"; then
    die 'the red copy still frees the previous holder: the check cannot bite'
fi
rm -f "$work/state2"

# 6. The packaging: the contract, the bp, the rc, the policy and the fragment.
python3 -I - "$root/contract/interfaces.json" "$root" <<'PY'
import json, sys
from pathlib import Path
contract = json.load(open(sys.argv[1], encoding="utf-8"))
module = next((m for m in contract.get("modules") or [] if m["name"] == "pc-hid"), None)
assert module, "the contract does not declare pc-hid"
assert module["sources"] == [], "pc-hid must be a module without sources"
for value in module["files"]:
    assert (Path(sys.argv[2]) / value).is_file(), f"{value} is missing"
PY
has "$module/overlay/Android.bp" 'name: "pc-hid"' 'Android.bp'
has "$module/overlay/Android.bp" 'vendor: true' 'Android.bp (vendor, the shape of the USB gadget HAL)'
has "$module/overlay/Android.bp" 'init_rc: ["pc-hid.rc"]' 'Android.bp (the init rc)'
has "$module/overlay/product.mk" 'PRODUCT_PACKAGES +=' 'product.mk'
has "$module/overlay/product.mk" '    pc-hid' 'product.mk (the package)'
has "$module/overlay/sepolicy/vendor/pc_hid.te" 'type pc_hid, domain;' 'pc_hid.te'
has "$module/overlay/sepolicy/vendor/pc_hid.te" 'init_daemon_domain(pc_hid)' 'pc_hid.te'
has "$module/overlay/sepolicy/vendor/pc_hid_types.te" 'type pc_hid_device, dev_type;' \
    'types (the vendor API PcTerminal can name)'
# BOARD_VENDOR_SEPOLICY_DIRS is not recursive: a .te below vendor/ is never compiled
# (ROM run 52063358068: unknown type pc_hid_device).
nested=$(find "$module/overlay/sepolicy/vendor" -mindepth 2 -name '*.te')
[ -z "$nested" ] || die "policy files the build would not compile: $nested"
has "$module/overlay/sepolicy/vendor/file_contexts" '/dev/hidg[0-9]+' 'file_contexts'
# A vendor daemon keeps its data under /data/vendor (sepolicy_test: every other
# /data type must be core data), and init creates the folder the helper writes in.
has "$module/overlay/sepolicy/vendor/file_contexts" '/data/vendor/pc-hid(/.*)?' 'file_contexts'
has "$module/overlay/pc-hid.rc" 'mkdir /data/vendor/pc-hid 0700 root root' 'pc-hid.rc (state folder)'
has "$module/overlay/pc-hid.c" '"/data/vendor/pc-hid/state"' 'pc-hid.c (state path)'
has "$module/overlay/sepolicy/vendor/file_contexts" 'pc_hid_socket' 'file_contexts'
# The rules alone: comments may name these two words; the l18 tests read
# their policy the same way.
grep -v '^[[:space:]]*#' "$module/overlay/sepolicy/vendor/pc_hid.te" > "$work/pc_hid.rules"
lacks "$work/pc_hid.rules" 'permissive' 'pc_hid.te (nothing permissive)'
lacks "$work/pc_hid.rules" 'neverallow' 'pc_hid.te (it names no neverallow)'

# 7. The policy compiles against the unmodified platform policy: the pinned
#    daemon te (plus the profile conf read, the one line the patch adds) and
#    the helper fragment, one assembly. The pins come from the network, the
#    PcTerminal's from the contract. Upstream checkpolicy again: without one,
#    the test fails.
sep_pin=50f04a0f2c10954c74fb4df1947db338332430d8
cache=${PC_HID_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l39}
checkpolicy=${CHECKPOLICY:-}
if [ -z "$checkpolicy" ] && command -v checkpolicy >/dev/null 2>&1; then
    checkpolicy=$(command -v checkpolicy)
fi
[ -n "$checkpolicy" ] || checkpolicy="$cache/selinux/checkpolicy/checkpolicy"
[ -x "$checkpolicy" ] || die "no checkpolicy at $checkpolicy: install it or set CHECKPOLICY"
sep="$cache/pin-sepolicy"
fetch_pin() {
    if [ ! -e "$1/.git" ]; then
        mkdir -p "$1"
        git -C "$1" init -q
    fi
    if ! git -C "$1" cat-file -e "$2^{commit}" 2>/dev/null; then
        git -C "$1" fetch -q --depth 1 "$3" "$2"
    fi
    git -C "$1" checkout -q FETCH_HEAD
}
fetch_pin "$sep" "$sep_pin" https://github.com/LineageOS/android_system_sepolicy \
    || die "the platform policy pin is not reachable"
read -r pc_url pc_commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
)
[ -n "${pc_url:-}" ] && [ -n "${pc_commit:-}" ] || die "the contract has no PcTerminal pin"
fetch_pin "$cache/pin-PcTerminal" "$pc_commit" "$pc_url" \
    || die "the PcTerminal pin is not reachable"
mkdir "$work/full"
pin=$cache/pin-PcTerminal
profile_patch=$root/modules/linux/patches/PcTerminal/0009-containerd-profile-policy.patch
# The profile conf read (modules/container-profile): the shipped PcTerminal
# patch applies to the pin and stays one allow rule.
git -C "$pin" reset -q --hard FETCH_HEAD
git -C "$pin" apply --check "$profile_patch" \
    || die "the profile policy patch does not apply to the PcTerminal pin"
git -C "$pin" apply "$profile_patch"
[ "$(grep -c 'allow pc_containerd system_file:file' "$pin/containerd/sepolicy/private/pc_containerd.te")" = 1 ] \
    || die 'the patched pin carries not exactly the profile conf read'
[ "$(grep -c '^[+-]allow ' "$profile_patch")" = 1 ] \
    || die 'the profile policy patch must stay one allow rule'
cp "$pin/containerd/sepolicy/private/pc_containerd.te" "$work/full/"
cp "$module/overlay/sepolicy/vendor/pc_hid.te" "$work/full/"
cp "$module/overlay/sepolicy/vendor/pc_hid_types.te" "$work/full/pc_hid_types.te"
bash "$root/modules/pc-hid/tests/policy/build.sh" "$sep" "$work/full.conf" "$work/full" \
    || die "the policy does not assemble"
python3 -I "$root/modules/pc-hid/tests/policy/strip_xperm.py" "$work/full.conf"
if "$checkpolicy" -M -c 30 -o "$work/full.bin" "$work/full.conf" >"$work/full.log" 2>&1; then
    printf 'policy probe full: ok\n'
else
    tail -20 "$work/full.log" >&2
    die "the policy does not compile against the unmodified platform policy"
fi

printf 'pc-hid tests passed\n'
