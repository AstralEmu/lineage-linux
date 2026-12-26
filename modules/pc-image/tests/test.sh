#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# pc-image (L37): the daemon provisions the embedded image at first boot. The
# pinned PcTerminal daemon is fetched, the linux module patch set applies to it
# in file-name order, and the provisioning work compiles and passes on the
# host: the pc-containerd daemon build, the embedded-image provisioning test
# (patch 0009) and the postmarketOS base-package test (patch 0010).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/pc-image-test.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }

for tool in cc zstd git; do
	command -v "$tool" > /dev/null || die "a $tool is required to build the daemon"
done

python3 "$root/tools/patchset.py" apply --cache "$work/ps" --source PcTerminal \
	> "$work/apply.log" \
	|| die "the PcTerminal patch set does not apply: $(tail -3 "$work/apply.log")"
printf "applied: %s\n" "$(sed -n 's/^applied //p' "$work/apply.log")"
pin=$work/ps/PcTerminal
[ -d "$pin/containerd/src" ] || die "$pin: no PcTerminal containerd to build"

make -C "$pin/containerd" --no-print-directory CC=cc "build/pc-containerd" \
	> "$work/daemon.log" 2>&1 \
	|| die "pc-containerd does not build: $(tail -3 "$work/daemon.log")"
printf "daemon: pc-containerd builds at the patched pin\n"

for test in test_provision test_basepkgs; do
	make -C "$pin/containerd" --no-print-directory CC=cc "build/$test" \
		> "$work/$test.log" 2>&1 \
		|| die "$test does not compile: $(tail -3 "$work/$test.log")"
	"$pin/containerd/build/$test" > "$work/$test.run" 2>&1 \
		|| die "$test fails: $(tail -3 "$work/$test.run")"
	printf "%s: ok\n" "$test"
done
printf "pc-image daemon tests passed\n"
