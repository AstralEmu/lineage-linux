#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The aarch64 half of the pc-containerd port's host tests, for a machine with an aarch64 cross
# compiler and the user-mode emulator (the container of tests/Containerfile.l6 has both):
#
#   cross.sh <tree>     every containerd host test and the daemon, built for aarch64 and run under
#                       QEMU; then the same build once aarch64 carries the x86_64 pivot_root number,
#                       which must fail the syscall table test
#
# CROSS_CC (default aarch64-linux-gnu-gcc) and QEMU (default qemu-aarch64) name the toolchain.
set -euo pipefail
tree=$(cd "${1:?usage: cross.sh <tree>}" && pwd)
cross=${CROSS_CC:-aarch64-linux-gnu-gcc}
qemu=${QEMU:-qemu-aarch64}
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

command -v "$cross" >/dev/null || die "$cross is not installed"
command -v "$qemu" >/dev/null || die "$qemu is not installed"

cd "$tree/containerd"
# shellcheck disable=SC2046 # the source list is every source but main.c
core=$(printf '%s\n' src/*.c | grep -v '^src/main\.c$')

build() { # <output dir> <sources...>
    local out=$1
    shift
    rm -rf "$out"
    mkdir -p "$out"
    for source in tests/test_*.c; do
        # shellcheck disable=SC2086 # $core is the word list built above
        "$cross" -O1 -g -Wall -Wextra -Werror -std=gnu11 -Isrc -o "$out/${source#tests/}" \
            "$source" $core -lzstd || return 1
    done
    # shellcheck disable=SC2086
    "$cross" -O1 -g -Wall -Wextra -Werror -std=gnu11 -Isrc -o "$out/pc-containerd" \
        src/main.c $core -lzstd
}

build build-arm64
for test in build-arm64/test_*; do
    if [ -d "$test" ]; then continue; fi
    if ! "$qemu" "$test" > "$test.log" 2>&1; then
        cat "$test.log" >&2
        die "aarch64 $(basename "$test") failed"
    fi
    bad=$(awk '/^(FAIL|.*failed$)/ { n++ } END { print n + 0 }' "$test.log")
    [ "$bad" = 0 ] || { cat "$test.log" >&2; die "aarch64 $(basename "$test"): $bad failure(s)"; }
    ran=$(awk '/^(ok|skip)/ { n++ } END { print n + 0 }' "$test.log")
    [ "$ran" -gt 0 ] || die "aarch64 $(basename "$test"): no check ran"
    printf 'aarch64 %s: %s checks ok, %s skipped\n' "$(basename "$test")" \
        "$(awk '/^ok/ { n++ } END { print n + 0 }' "$test.log")" \
        "$(awk '/^skip/ { n++ } END { print n + 0 }' "$test.log")"
done
grep -q 'ARM aarch64' <<< "$(file -b build-arm64/pc-containerd)" || die 'the daemon is not an aarch64 binary'
printf 'aarch64 pc-containerd: %s\n' "$(file -b build-arm64/pc-containerd | cut -d, -f1-2)"

# The table must matter: aarch64 carrying the x86_64 pivot_root number fails the syscall test.
red=$tree-red
rm -rf "$red"
cp -a "$tree" "$red"
sed -i 's/^#define PC_SYS_pivot_root 41$/#define PC_SYS_pivot_root 155/' "$red/containerd/src/sys_compat.h"
grep -qx '#define PC_SYS_pivot_root 155' <<< "$(sed -n '/__aarch64__/,/^#endif/p' "$red/containerd/src/sys_compat.h")" \
    || die 'the red copy still carries the aarch64 pivot_root number'
# shellcheck disable=SC2086 # $core is the word list built above
( cd "$red/containerd" && "$cross" -O1 -g -Wall -Wextra -Werror -std=gnu11 -Isrc \
    -o build-red-test_syscalls tests/test_syscalls.c $core -lzstd )
if "$qemu" "$red/containerd/build-red-test_syscalls" > red.log 2>&1; then
    die 'the syscall test passed with the x86_64 pivot_root number on aarch64: it does not bite'
fi
grep -q 'CHECK(PC_SYS_pivot_root == SYS_pivot_root) failed' red.log \
    || die "the red run failed on something else: $(cat red.log)"
rm -rf "$red" red.log
printf 'red aarch64 syscalls: the x86_64 pivot_root number is refused\n'
echo 'l6 cross: all tests passed'
