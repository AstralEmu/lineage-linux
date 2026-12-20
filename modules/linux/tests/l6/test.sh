#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L6: pc-containerd on arm64, with its host tests on both architectures.
#
# Fetches the pinned PcTerminal checkout (contract/interfaces.json), applies modules/linux/patches/PcTerminal/*.patch
# in sorted order, then runs modules/linux/tests/l6/run.sh on the result: the containerd host tests natively,
# the same tests cross-built for aarch64 and run under the user-mode emulator, the app's Kotlin
# core when ANDROID_BUILD_TOP names a synced tree, and the red run that proves each check bites.
#
# The aarch64 toolchain comes from the host when it has one, otherwise from the container of
# modules/linux/tests/Containerfile.l6, built here once.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l6-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# The pin, and its checkout in the cache (like tools/check_contract.py's upstream mode).
read -r url commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die 'the contract has no PcTerminal pin'
cache=${L6_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l6}/PcTerminal
if [ ! -d "$cache/.git" ]; then
    mkdir -p "$cache"
    git -C "$cache" init -q
    git -C "$cache" fetch -q --depth 1 "$url" "$commit"
    git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"

# A scratch copy: the patches are applied here, the cache stays at the pin.
cp -a "$cache" "$work/tree"
for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
    git -C "$work/tree" apply --check "$patch" || die "$(basename "$patch") does not apply to the pin"
    git -C "$work/tree" apply "$patch"
done
printf 'patched: %s patch(es) on %s\n' "$(find "$root/modules/linux/patches/PcTerminal" -name '*.patch' | wc -l)" "$commit"

# The aarch64 toolchain of modules/linux/tests/Containerfile.l6, when this host has none.
if ! command -v aarch64-linux-gnu-gcc >/dev/null || ! command -v qemu-aarch64 >/dev/null; then
    command -v podman >/dev/null || die 'no aarch64 cross toolchain here and no podman for modules/linux/tests/Containerfile.l6'
    L6_IMAGE=localhost/lineage-linux-l6-test
    podman build -q -t "$L6_IMAGE" -f "$root/modules/linux/tests/Containerfile.l6" "$root/modules/linux/tests" >/dev/null
    export L6_IMAGE
fi

bash "$root/modules/linux/tests/l6/run.sh" "$work/tree"
echo 'l6 tests passed'
