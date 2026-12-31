#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L7: the arm64 distribution image and the in-container bundle.
#
# Fetches the pinned PcTerminal and PcWayland checkouts (contract/interfaces.json), applies the patch sets of
# this repository in file-name order, then runs modules/linux/tests/l7/run.sh on the result: the daemon's host tests on both
# architectures with the red run that proves the arm64 locale check bites, and the X11 bundle, built for the
# device's architecture, judged by the compositor's own test.
#
# The aarch64 toolchain, patchelf and the emulator come from this host when it has them, otherwise from the
# container of modules/linux/tests/Containerfile.l7, built here once.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l7-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# The pin of a source, and its checkout at that pin with the repository's patches applied (like
# tools/check_contract.py's upstream mode).
pin() { # <source>
	python3 - "$root/contract/interfaces.json" "$1" <<'PY'
import json
import sys

source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"][sys.argv[2]]
print(source["url"], source["commit"])
PY
}
checkout() { # <source> <dir>
	local url commit cache patch
	cache=${L7_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l7}/$1
	read -r url commit < <(pin "$1")
	[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die "the contract has no $1 pin"
	if [ ! -d "$cache/.git" ]; then
		mkdir -p "$cache"
		git -C "$cache" init -q
		git -C "$cache" fetch -q --depth 1 "$url" "$commit"
		git -C "$cache" checkout -q FETCH_HEAD
	fi
	[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"
	cp -a "$cache" "$2"
	for patch in "$root/modules/linux/patches/$1"/*.patch; do
		git -C "$2" apply --check "$patch" || die "$1: $(basename "$patch") does not apply to the pin"
		git -C "$2" apply "$patch"
	done
}

checkout PcTerminal "$work/pcterminal"
checkout PcWayland "$work/pcwayland"
printf 'patched: %s PcTerminal and %s PcWayland patch(es) on their pins\n' \
	"$(find "$root/modules/linux/patches/PcTerminal" -name '*.patch' | wc -l)" \
	"$(find "$root/modules/linux/patches/PcWayland" -name '*.patch' | wc -l)"

if command -v aarch64-linux-gnu-gcc >/dev/null && command -v qemu-aarch64 >/dev/null \
	&& command -v patchelf >/dev/null; then
	bash "$root/modules/linux/tests/l7/run.sh" "$work"
else
	command -v podman >/dev/null || die 'no aarch64 cross toolchain, no patchelf here, and no podman for modules/linux/tests/Containerfile.l7'
	image=localhost/lineage-linux-l7-test
	podman build -q -t "$image" -f "$root/modules/linux/tests/Containerfile.l7" "$root/modules/linux/tests" >/dev/null
	# As this user, not root: the suites run unprivileged on a host.
	podman run --rm --network none --userns=keep-id \
		-v "$work:/work:z" -v "$root/modules/linux/tests/l7:/l7:ro,z" \
		"$image" bash /l7/run.sh /work
fi
echo 'l7 tests passed'
