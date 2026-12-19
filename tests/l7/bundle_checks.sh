#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The X11 bundle of a patched PcWayland tree, assembled here and judged by the compositor's own test
# (tests/test_x11_bundle.py): a bundle built as x11/build_in_container.sh builds one passes, and four broken
# ones are refused by the check that should refuse them.
#
#   bundle_checks.sh <pcwayland tree> <work dir>
#
# Runs where patchelf, binutils and a compiler are installed (tests/Containerfile.l7). The aarch64 part also
# needs aarch64-linux-gnu-gcc; the bundle is only read, so no emulator is needed.
set -euo pipefail
tree=$(cd "${1:?usage: bundle_checks.sh <tree> <work>}" && pwd)
mkdir -p "${2:?usage: bundle_checks.sh <tree> <work>}"
work=$(cd "$2" && pwd)
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
root=/run/pc-x11 # where a container gets the bundle (PcTerminal's README)

interpreter() { LC_ALL=C readelf -l "$1" 2>/dev/null | sed -n 's/^ *\[Requesting program interpreter: \(.*\)\]$/\1/p'; }

program=$work/program.c
printf '#include <stdio.h>\nint main(void) { puts("bundle"); return 0; }\n' > "$program"

# A bundle as x11/build_in_container.sh makes one: four programs through one loader, that loader and their C
# library in lib/, the XKB data. The loader is the one the compiler's own programs ask for, whatever this
# distro names it on this architecture.
make_bundle() { # <dir> <compiler>
	local dir=$1 cc=$2 loader name
	rm -rf "$dir"
	mkdir -p "$dir/bin" "$dir/lib" "$dir/share/X11/xkb/rules"
	"$cc" -o "$dir/bin/Xwayland" "$program"
	for name in xwayland-satellite xkbcomp dbus-daemon; do cp "$dir/bin/Xwayland" "$dir/bin/$name"; done
	loader=$(interpreter "$dir/bin/Xwayland")
	[ -n "$loader" ] || die "$cc made no dynamic program"
	cp -L "$loader" "$dir/lib/$(basename "$loader")"
	cp -L "$("$cc" -print-file-name=libc.so.6)" "$dir/lib/"
	touch "$dir/share/X11/xkb/rules/evdev"
	for name in "$dir"/bin/*; do
		patchelf --set-interpreter "$root/lib/$(basename "$loader")" --set-rpath "$root/lib" "$name"
	done
}

judge() { # <label> <bundle> <pass|fail> [<test that must refuse it>]
	local label=$1 bundle=$2 want=$3 test=${4:-} out
	if out=$(PC_X11_BUNDLE="$bundle" python3 "$tree/tests/test_x11_bundle.py" 2>&1); then
		[ "$want" = pass ] || die "$label: the bundle test accepted a broken bundle: $out"
		printf 'bundle %s: ok\n' "$label"
	else
		[ "$want" = fail ] || die "$label: the bundle test refused a good bundle: $(tail -n 20 <<<"$out")"
		grep -q "$test" <<<"$out" || die "$label: the run failed on something else: $(tail -n 20 <<<"$out")"
		printf 'bundle %s: refused by %s\n' "$label" "$test"
	fi
}

good=$work/bundle-good
make_bundle "$good" "${CC:-cc}"
judge good "$good" pass

# A program left on the container's loader: it runs on this image, not on the device.
outside=$work/bundle-outside-loader
cp -a "$good" "$outside"
"${CC:-cc}" -o "$outside/bin/xkbcomp" "$program"
judge outside-loader "$outside" fail test_programs_run_through_one_loader_of_the_bundle

# A library the container has and the bundle does not.
missing=$work/bundle-missing-library
cp -a "$good" "$missing"
rm -f "$missing/lib/libc.so.6"
judge missing-library "$missing" fail test_every_needed_library_is_in_the_bundle

# Xwayland drawing with the container's Mesa instead of the bundle's.
gpu=$work/bundle-gpu-outside
cp -a "$good" "$gpu"
patchelf --add-needed libEGL.so.1 "$gpu/bin/Xwayland"
judge gpu-outside "$gpu" fail test_xwayland_draws_with_the_bundles_mesa

if command -v aarch64-linux-gnu-gcc >/dev/null; then
	# A program of another architecture than the rest of the bundle.
	mixed=$work/bundle-mixed
	cp -a "$good" "$mixed"
	aarch64-linux-gnu-gcc -o "$mixed/bin/dbus-daemon" "$program"
	patchelf --set-interpreter "$root/lib/$(basename "$(interpreter "$mixed/bin/dbus-daemon")")" \
		--set-rpath "$root/lib" "$mixed/bin/dbus-daemon"
	judge mixed-architectures "$mixed" fail test_the_bundle_is_one_architecture

	# The arm64 bundle itself: its own loader, the arm64 C library, one architecture.
	arm=$work/bundle-aarch64
	make_bundle "$arm" aarch64-linux-gnu-gcc
	judge aarch64 "$arm" pass
else
	printf 'bundle aarch64: skipped (no aarch64-linux-gnu-gcc)\n'
fi
echo 'x11 bundle checks passed'
