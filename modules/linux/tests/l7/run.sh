#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The checks of L7 on two patched checkouts, on this host or inside the container of tests/Containerfile.l7:
#   - the bundle build scripts and their test name no architecture;
#   - the daemon's host tests pass natively and for aarch64, its locale detection on a musl rootfs of any
#     architecture included, and the red run (the x86_64-only musl check back) fails on aarch64;
#   - the X11 bundle itself: a good one passes the compositor's test, four broken ones are refused
#     (tests/l7/bundle_checks.sh).
#
#   run.sh <work dir>     holding pcterminal/ and pcwayland/, each patched at its pin
#
# CC, CROSS_CC and QEMU name the toolchains (cc, aarch64-linux-gnu-gcc, qemu-aarch64).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(cd "${1:?usage: run.sh <work>}" && pwd)
pt=$work/pcterminal
pw=$work/pcwayland
cc=${CC:-cc}
cross=${CROSS_CC:-aarch64-linux-gnu-gcc}
qemu=${QEMU:-qemu-aarch64}
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# ---- the bundle scripts and their test name no architecture ------------------------------------------
for script in "$pw/x11/build_bundle.sh" "$pw/x11/build_in_container.sh"; do
	bash -n "$script" || die "$(basename "$script") has a syntax error"
done
# Only code: the comments say which folder each distro has, which is the point.
if grep -nE '^[^#]*/usr/lib64' "$pw/x11/build_bundle.sh" "$pw/x11/build_in_container.sh"; then
	die 'the bundle build still names the library folder of one architecture'
fi
if grep -nE "^[^#]*set-interpreter \"\\\$ROOT/lib/ld-" "$pw/x11/build_bundle.sh" "$pw/x11/build_in_container.sh"; then
	die 'the bundle build still names the loader of one architecture'
fi
grep -Fq 'bundle_loader' "$pw/x11/build_in_container.sh" \
	|| die 'the bundle build does not read the loader its programs ask for'
grep -Fq 'machine_of' "$pw/x11/build_in_container.sh" || die 'the bundle build does not check the architecture of its files'
# Prose may name both loaders; no constant of the test may pick one.
if grep -nE '^[A-Za-z_]+ *= *f?"[^"]*ld-' "$pw/tests/test_x11_bundle.py"; then
	die 'the bundle test still holds the name of one architecture'
fi
printf 'x11: the bundle build and its test name no architecture\n'

# ---- pc-containerd's host tests, natively and for aarch64 ---------------------------------------------
core=$(printf '%s\n' "$pt"/containerd/src/*.c | grep -v '/main\.c$')
# The native daemon goes where its protocol test looks for it (containerd/build, as the upstream Makefile
# puts it); the aarch64 one to a folder of the run.
build_tests() { # <compiler> <out dir>
	local compiler=$1 out=$2 source
	rm -rf "$out"
	mkdir -p "$out"
	for source in "$pt"/containerd/tests/test_*.c; do
		# shellcheck disable=SC2086 # $core is the word list of the sources but main.c
		"$compiler" -O1 -g -Wall -Wextra -Werror -std=gnu11 -I"$pt/containerd/src" \
			-o "$out/$(basename "$source" .c)" "$source" $core -lzstd
	done
	# shellcheck disable=SC2086
	"$compiler" -O1 -g -Wall -Wextra -Werror -std=gnu11 -I"$pt/containerd/src" \
		-o "$out/pc-containerd" "$pt/containerd/src/main.c" $core -lzstd
}

run_suite() { # <label> <dir> [<emulator>]
	local label=$1 dir=$2 emu=${3:-} test log bad ran count=0
	for test in "$dir"/test_*; do
		[ -x "$test" ] || continue
		log=$test.log
		$emu "$test" > "$log" 2>&1 || { cat "$log" >&2; die "$label $(basename "$test") failed"; }
		bad=$(awk '/^(FAIL|.*failed$)/ { n++ } END { print n + 0 }' "$log")
		[ "$bad" = 0 ] || { cat "$log" >&2; die "$label $(basename "$test"): $bad failure(s)"; }
		ran=$(awk '/^(ok|skip)/ { n++ } END { print n + 0 }' "$log")
		[ "$ran" -gt 0 ] || die "$label $(basename "$test"): no check ran"
		count=$((count + 1))
	done
	[ "$count" -gt 0 ] || die "$label: no test binary was built"
	printf '%s: %s test binaries green\n' "$label" "$count"
}

build_tests "$cc" "$pt/containerd/build"
run_suite native "$pt/containerd/build"
(
	cd "$pt/containerd" && python3 -m unittest discover -s tests -p 'test_*.py'
) > "$work/daemon.log" 2>&1 || { cat "$work/daemon.log" >&2; die 'the daemon protocol test failed'; }
grep -q '^OK' "$work/daemon.log" || die "the daemon protocol test did not pass: $(tail -n 3 "$work/daemon.log")"
printf 'native daemon protocol: %s\n' "$(grep -E '^(Ran|OK)' "$work/daemon.log" | tr '\n' ' ')"

build_tests "$cross" "$work/build-arm64"
grep -q 'ARM aarch64' <<<"$(file -b "$work/build-arm64/pc-containerd")" || die 'the daemon is not an aarch64 binary'
run_suite aarch64 "$work/build-arm64" "$qemu"
grep -qx 'ok   musl_takes_every_locale_on_every_architecture' "$work/build-arm64/test_settings.log" \
	|| die 'the aarch64 run did not take the musl loader of its own architecture'

# ---- the red run: the x86_64-only musl check back, which must fail on aarch64 --------------------------
red=$work/pcterminal-red
rm -rf "$red"
cp -a "$pt" "$red"
python3 - "$red/containerd/src/settings.c" <<'PY'
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
start = text.index("/* The musl loader is named")
end = text.index("\n", text.index("static int is_musl")) + 1
upstream = ('/* musl has no locale files: any name works for its UTF-8. */\n'
            'static int is_musl(int root) { return is_in_root(root, "lib/ld-musl-x86_64.so.1", 0); }\n')
path.write_text(text[:start] + upstream + text[end:], encoding="utf-8")
PY
grep -Fq 'ld-musl-x86_64' "$red/containerd/src/settings.c" || die 'the red copy still carries the architecture-neutral check'
# The red copy's own sources, not the green tree's: the check under test lives in settings.c.
red_core=$(printf '%s\n' "$red"/containerd/src/*.c | grep -v '/main\.c$')
# shellcheck disable=SC2086
"$cross" -O1 -g -Wall -Wextra -Werror -std=gnu11 -I"$red/containerd/src" \
	-o "$work/red-test_settings" "$red/containerd/tests/test_settings.c" $red_core -lzstd
if "$qemu" "$work/red-test_settings" > "$work/red.log" 2>&1; then
	die 'test_settings passed with the x86_64-only musl check on aarch64: it does not bite'
fi
grep -q 'FAIL musl_takes_every_locale_on_every_architecture' "$work/red.log" \
	|| die "the red run failed on something else: $(cat "$work/red.log")"
printf 'red aarch64 locale: an arm64 musl rootfs is not called a glibc\n'

# ---- the bundle ----------------------------------------------------------------------------------------
bash "$here/bundle_checks.sh" "$pw" "$work"
echo 'l7 run: all checks passed'
