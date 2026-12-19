#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds and runs the host tests of a patched PcTerminal checkout, natively and for aarch64.
#
#   run.sh <tree>            the checkout to test (already at the pin, patches applied)
#   CC                       the host compiler (default cc)
#   CROSS_CC, QEMU           the aarch64 cross compiler and user-mode emulator (default
#                            aarch64-linux-gnu-gcc, qemu-aarch64); without them, L6_IMAGE names the
#                            built container of tests/Containerfile.l6, which runs cross.sh instead
#   ANDROID_BUILD_TOP        a synced tree holding kotlinc and JUnit, when the Kotlin core is run
#
# Prints one line per test binary and a red line per check that had to bite, and exits non-zero
# as soon as a build or a test fails.
set -euo pipefail
tree=$(cd "${1:?usage: run.sh <tree>}" && pwd)
cd "$tree/containerd"
cc=${CC:-cc}
cross=${CROSS_CC:-aarch64-linux-gnu-gcc}
qemu=${QEMU:-qemu-aarch64}
core=$(printf '%s\n' src/*.c | grep -v '^src/main\.c$')

die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# One binary per tests/test_*.c, as the upstream Makefile builds them.
build_tests() { # <compiler> <output dir>
    local compiler=$1 out=$2
    mkdir -p "$out"
    for source in tests/test_*.c; do
        # shellcheck disable=SC2086 # $core is the word list of every source but main.c
        "$compiler" -O1 -g -Wall -Wextra -Werror -std=gnu11 -Isrc -o "$out/${source#tests/}" \
            "$source" $core -lzstd || return 1
    done
    # shellcheck disable=SC2086
    "$compiler" -O1 -g -Wall -Wextra -Werror -std=gnu11 -Isrc -o "$out/pc-containerd" \
        src/main.c $core -lzstd
}

count() { # <log> <regex>: the lines that match, counted
    awk -v re="$2" '$0 ~ re { n++ } END { print n + 0 }' "$1"
}

summary() { # <log> <label>: every line is ok or skip, and none is a failure
    local log=$1 label=$2 bad ran
    bad=$(count "$log" '^(FAIL|.*failed$)')
    [ "$bad" = 0 ] || die "$label: $bad failure(s): $(awk '/^(FAIL|.*failed$)/ { print; if (++n == 3) exit }' "$log")"
    ran=$(count "$log" '^(ok|skip)')
    [ "$ran" -gt 0 ] || die "$label: no check ran"
}

# ---- native --------------------------------------------------------------------------------
rm -rf build
build_tests "$cc" build
for test in build/test_*; do
    "$test" > "$test.log" 2>&1 || { cat "$test.log" >&2; die "$(basename "$test") failed"; }
    summary "$test.log" "$(basename "$test")"
    printf 'native %s: %s checks ok, %s skipped\n' "$(basename "$test")" \
        "$(count "$test.log" '^ok')" "$(count "$test.log" '^skip')"
done
python3 -m unittest discover -s tests -p 'test_*.py' > python.log 2>&1 || { cat python.log >&2; die 'the daemon protocol test failed'; }
grep -q '^OK' python.log || grep -q '^Ran ' python.log || die 'the daemon protocol test ran nothing'
printf 'native daemon protocol: %s\n' "$(grep -E '^(Ran|OK)' python.log | tr '\n' ' ')"

# ---- aarch64 -------------------------------------------------------------------------------
# cross.sh builds and runs the same tests for aarch64, on this host when it has the toolchain,
# otherwise inside the container of tests/Containerfile.l6 (its image is built by test.sh).
here=$(cd "$(dirname "$0")" && pwd)
if command -v "$cross" >/dev/null && command -v "$qemu" >/dev/null; then
    CROSS_CC=$cross QEMU=$qemu sh "$here/cross.sh" "$tree"
elif [ -n "${L6_IMAGE:-}" ]; then
    printf 'aarch64: no %s/%s here, using %s\n' "$cross" "$qemu" "$L6_IMAGE"
    # As this user, not root: the suite runs unprivileged on a host, and a test that changes the
    # file-system uid must not suddenly have the rights of root.
    podman run --rm --network none --userns=keep-id \
        -v "$(dirname "$tree"):/work:z" -v "$here:/l6:ro,z" \
        -e "CROSS_CC=$cross" -e "QEMU=$qemu" \
        "$L6_IMAGE" bash /l6/cross.sh "/work/$(basename "$tree")"
else
    die "no aarch64 toolchain here ($cross, $qemu) and L6_IMAGE names no container image"
fi

# ---- the app's image architecture ----------------------------------------------------------
index=$tree/core/src/org/lineageos/pcterminal/core/ImageIndex.kt
arch=$tree/core/src/org/lineageos/pcterminal/core/DeviceArch.kt
if grep -Eq '"amd64"' "$index"; then die 'ImageIndex.kt still names the image architecture'; fi
grep -Fq 'fun parse(text: String, arch: String)' "$index" || die 'ImageIndex.parse does not take the architecture'
grep -Fq 'Build.SUPPORTED_ABIS' "$tree/src/org/lineageos/pcterminal/Installer.kt" \
    || die 'the installer does not read the device ABIs'
if grep -Eqi '\b(odin2?thor|thor)\b' "$arch"; then die 'DeviceArch.kt names the device'; fi
printf 'app: the image architecture comes from the device\n'

# ---- the Kotlin core, when a synced tree provides the compiler -----------------------------
top=${ANDROID_BUILD_TOP:-}
if [ -n "$top" ] && [ -x "$top/external/kotlinc/bin/kotlinc" ] && [ -f "$top/prebuilts/devtools/tools/lib/junit-4.12.jar" ]; then
    JAVA_HOME=$top/prebuilts/jdk/jdk21/linux-x86 PATH=$top/prebuilts/jdk/jdk21/linux-x86/bin:$PATH \
        ANDROID_BUILD_TOP=$top sh "$tree/core/run_tests.sh" > kotlin.log 2>&1 \
        || { tail -n 40 kotlin.log >&2; die 'the Kotlin core suite failed'; }
    grep -q '^OK (' kotlin.log || die "the Kotlin core suite did not pass: $(tail -n 3 kotlin.log)"
    printf 'kotlin core: %s\n' "$(grep '^OK (' kotlin.log)"

    # Red: with the architecture hardcoded again, the arm64 catalog test must fail.
    cp -a "$tree" "$tree-red-kotlin"
    sed -i 's/it\[2\] == arch/it[2] == "amd64"/' "$tree-red-kotlin/core/src/org/lineageos/pcterminal/core/ImageIndex.kt"
    if JAVA_HOME=$top/prebuilts/jdk/jdk21/linux-x86 PATH=$top/prebuilts/jdk/jdk21/linux-x86/bin:$PATH \
        ANDROID_BUILD_TOP=$top sh "$tree-red-kotlin/core/run_tests.sh" > kotlin-red.log 2>&1; then
        die 'the Kotlin suite passed with the architecture hardcoded: it does not bite'
    fi
    grep -q 'keepsTheArm64BuildWhenThatIsTheDevice' kotlin-red.log \
        || die "the red Kotlin run failed on something else: $(tail -n 5 kotlin-red.log)"
    printf 'red kotlin core: a hardcoded amd64 catalog is refused\n'
    rm -rf "$tree-red-kotlin"
else
    printf 'kotlin core: skipped (no synced tree: set ANDROID_BUILD_TOP to one with external/kotlinc)\n'
fi

echo 'l6 run: all tests passed'
