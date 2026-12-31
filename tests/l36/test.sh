#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L36: host tests of the postmarketOS/Alpine + systemd image build of image/.
#
#   static    bash -n and shellcheck (the pinned shellcheck image of the lint),
#             the python helpers compiled (and ruff when the host has it);
#   unit      gen_steps.py shapes the steps; verify-image.sh passes a fixture root and
#             refuses four broken ones (wrong init, missing repositories, a glibc loader,
#             corrupted checksums);
#   end to end  build-image.sh assembles the image in the qemu VM (a real aarch64 build,
#             the contract check included) and the qemu-user smoke runs its binaries.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
TMPDIR=${TMPDIR:-/tmp}
work=$(mktemp -d "$TMPDIR/l36-test.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }

# ---- static ------------------------------------------------------------------------------
for script in image/build-image.sh image/verify-image.sh tests/l36/test.sh; do
	bash -n "$root/$script" || die "$script has a syntax error"
done
printf "static: bash -n ok\n"
engine=
for candidate in podman docker; do
	command -v "$candidate" >/dev/null && { engine=$candidate; break; }
done
[ -n "$engine" ] || die "shellcheck runs in a container and no podman or docker exists here"
cd "$root"
"$engine" run --rm -v "$PWD:/mnt:ro" -w /mnt docker.io/koalaman/shellcheck:v0.12.0 -x \
	image/build-image.sh image/verify-image.sh tests/l36/test.sh > /dev/null \
	|| die "shellcheck refused the shell scripts"
printf "static: shellcheck ok\n"
python3 -m py_compile image/gen_steps.py image/vmdrive.py \
	|| die "the python helpers do not compile"
if command -v ruff >/dev/null; then
	ruff format --check image/gen_steps.py image/vmdrive.py > /dev/null \
		|| die "ruff format refuses the python helpers"
	ruff check image/gen_steps.py image/vmdrive.py > /dev/null \
		|| die "ruff refuses the python helpers"
	printf "static: ruff ok\n"
else
	printf "static: ruff not on this host: only the compile check ran\n"
fi

# ---- unit: the steps and the contract check ---------------------------------------------
python3 image/gen_steps.py --out "$work/steps.json" --packages "alpine-base,bash" \
	--http-base http://10.0.2.2:1 > /dev/null
python3 - "$work/steps.json" <<'PY'
import json, sys
steps = json.load(open(sys.argv[1]))
assert isinstance(steps, list) and len(steps) == 5, steps
assert steps[1][0].startswith("rm -rf /build"), steps[1][0]
assert "wget -q http://10.0.2.2:1/share/pmos.pub" in steps[1][0], steps[1][0]
assert "apk --root /build update" in steps[3][0] and "ln -sf /usr/lib/systemd/systemd" in steps[3][0], steps[3][0]
print("unit: gen_steps ok")
PY
python3 image/gen_steps.py --out "$work/steps-flatpak.json" \
	--packages "alpine-base,flatpak" --http-base http://10.0.2.2:1 \
	--flatpak-remote-url https://dl.flathub.org/repo/flathub.flatpakrepo > /dev/null
python3 - "$work/steps-flatpak.json" <<'PY'
import json, sys
steps = json.load(open(sys.argv[1]))
config = steps[3][0]
assert "remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo" in config, config
assert "apk-first-filter" in config, config
assert "multi-user.target.wants/apk-first-filter" in config, config
print("unit: gen_steps flatpak ok")
PY

fixture=$work/fx/images/postmarketos/26.12/arm64/default/20261221_00:00
rootfx=$work/fxroot
make_fixture() { # <root>
	mkdir -p "$1/sbin" "$1/usr/lib/systemd" "$1/usr/lib/systemd/system" "$1/lib" \
		"$1/etc/apk/keys" "$1/usr/lib/tmpfiles.d" "$1/etc/sudoers.d" \
		"$1/var/lib/flatpak/repo" "$1/usr/libexec" \
		"$1/etc/systemd/system/multi-user.target.wants"
	ln -sf /usr/lib/systemd/systemd "$1/sbin/init"
	touch "$1/usr/lib/systemd/systemd"; chmod +x "$1/usr/lib/systemd/systemd"
	: > "$1/lib/ld-musl-aarch64.so.1"
	printf "alpine-base\npostmarketos-base-systemd\nbash\nflatpak\ndiscover-backend-flatpak\n" > "$1/etc/apk/world"
	printf "https://dl-cdn.alpinelinux.org/alpine/v3.25/main/\nhttps://dl-cdn.alpinelinux.org/alpine/v3.25/community/\nhttps://mirror.nura.eco/postmarketos/v26.12/\nhttps://mirror.nura.eco/postmarketos/extra-repos/systemd/v26.12/\n" > "$1/etc/apk/repositories"
	: > "$1/etc/apk/keys/build.postmarketos.org.rsa.pub"
	: > "$1/etc/apk/keys/alpine-devel@lists.alpinelinux.org-66ba20fe.rsa.pub"
	printf "d /run/pc-wayland 0777 root root -\nd /run/pc-x11 0777 root root -\n" > "$1/usr/lib/tmpfiles.d/30-pc-containerd.conf"
	# L67: the sudo of the container asks the device credential, one approval per command;
	# the passwordless file stays in the fixture only for its own red case below.
	printf '%s\n' '%sudo ALL=(ALL) ALL' 'Defaults timestamp_timeout=0' > "$1/etc/sudoers.d/50-pc-auth"
	printf '%s\n' 'auth required pam_pc_auth.so' 'account required pam_permit.so' \
		'password required pam_deny.so' 'session required pam_permit.so' > "$1/etc/pam.d/sudo"
	: > "$1/usr/lib/security/pam_pc_auth.so"
	printf 'root:!::0:::::\n' > "$1/etc/shadow"
	printf '%s\n' '%sudo ALL=(ALL) NOPASSWD: ALL' > "$1/etc/sudoers.d/50-pc-no-passwd"
	printf "ID=nura\nID_LIKE=alpine\n" > "$1/etc/os-release"
	: > "$1/etc/machine-id"
	# the app store of L60: the flatpak fallback and the apk-first filter it ships
	printf '[remote "flathub"]\nurl=https://dl.flathub.org/repo/\n' > "$1/var/lib/flatpak/repo/config"
	: > "$1/usr/libexec/apk-first-filter"
	: > "$1/usr/lib/systemd/system/apk-first-filter.service"
	printf 'ExecStart=/usr/libexec/apk-first-filter\n' >> "$1/usr/lib/systemd/system/apk-first-filter.service"
	: > "$1/usr/lib/systemd/system/apk-first-filter.path"
	printf 'PathChanged=/var/lib/flatpak/appstream/flathub/aarch64\nUnit=apk-first-filter.service\n' \
		>> "$1/usr/lib/systemd/system/apk-first-filter.path"
	chmod +x "$1/usr/libexec/apk-first-filter"
	ln -sf ../../../usr/lib/systemd/system/apk-first-filter.service \
		"$1/etc/systemd/system/multi-user.target.wants/apk-first-filter.service"
	ln -sf ../../../usr/lib/systemd/system/apk-first-filter.path \
		"$1/etc/systemd/system/multi-user.target.wants/apk-first-filter.path"
}
pack_fixture() { # <root> <image dir>
	mkdir -p "$2"
	tar -C "$1" -c . | xz -T0 > "$2/rootfs.tar.xz"
	(cd "$2" && sha256sum rootfs.tar.xz > SHA256SUMS)
}
make_fixture "$rootfx"
pack_fixture "$rootfx" "$fixture"
bash image/verify-image.sh "$fixture" > /dev/null || die "verify-image.sh refused a good fixture"
printf "unit: verify-image green fixture ok\n"

expect_failure() { # <name> <cmd...>
	local name=$1; shift
	if "$@" > "$work/red.log" 2>&1; then
		die "verify-image.sh accepted the broken fixture: $name"
	fi
	printf "unit: %s refused ok\n" "$name"
}
wrong_init=$work/fx-wrong-init/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-wrong-init"
rm "$work/fx-wrong-init/sbin/init"
ln -sf /bin/busybox "$work/fx-wrong-init/sbin/init"
pack_fixture "$work/fx-wrong-init" "$wrong_init"
expect_failure "busybox init" bash image/verify-image.sh "$wrong_init"

norepos=$work/fx-no-repos/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-no-repos"
rm "$work/fx-no-repos/etc/apk/repositories"
pack_fixture "$work/fx-no-repos" "$norepos"
expect_failure "no repositories" bash image/verify-image.sh "$norepos"

glibc=$work/fx-glibc/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-glibc"
: > "$work/fx-glibc/usr/lib/ld-linux-aarch64.so.1"
pack_fixture "$work/fx-glibc" "$glibc"
expect_failure "glibc loader" bash image/verify-image.sh "$glibc"

noflathub=$work/fx-no-flathub/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-no-flathub"
rm "$work/fx-no-flathub/var/lib/flatpak/repo/config"
pack_fixture "$work/fx-no-flathub" "$noflathub"
expect_failure "no flathub remote" bash image/verify-image.sh "$noflathub"

nofilter=$work/fx-no-filter/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-no-filter"
rm "$work/fx-no-filter/usr/libexec/apk-first-filter"
pack_fixture "$work/fx-no-filter" "$nofilter"
expect_failure "no apk-first filter" bash image/verify-image.sh "$nofilter"

nopass=$work/fx-nopass/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-nopass"
printf '%s\n' '%sudo ALL=(ALL) NOPASSWD: ALL' > "$work/fx-nopass/etc/sudoers.d/50-pc-auth"
pack_fixture "$work/fx-nopass" "$nopass"
expect_failure "passwordless sudoers" bash image/verify-image.sh "$nopass"

suff=$work/fx-suff/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-suff"
sed -i 's/auth required/auth sufficient/' "$work/fx-suff/etc/pam.d/sudo"
pack_fixture "$suff" "$suff.img"
expect_failure "skippable PAM module" bash image/verify-image.sh "$suff.img"

nomod=$work/fx-nomod/images/postmarketos/26.12/arm64/default/x
cp -a "$rootfx" "$work/fx-nomod"
rm "$work/fx-nomod/usr/lib/security/pam_pc_auth.so"
pack_fixture "$nomod" "$nomod.img"
expect_failure "missing PAM module" bash image/verify-image.sh "$nomod.img"

badsum=$work/fx-badsum/images/postmarketos/26.12/arm64/default/x
pack_fixture "$rootfx" "$badsum"
printf x >> "$badsum/rootfs.tar.xz"
expect_failure "corrupted image" bash image/verify-image.sh "$badsum"

# ---- end to end: the real build, judged by the delivered script --------------------------
bash image/build-image.sh --out "$work/out" --boot-timeout 420 || die "build-image.sh failed"
imgdir=$(find "$work/out/images" -name rootfs.tar.xz | head -1)
dir=$(dirname "$imgdir")
[ -s "$dir"/rootfs.tar.xz ] || die "the build left no rootfs.tar.xz"
grep -Eq "^postmarketos;[0-9][0-9]\.[0-9][0-9];arm64;default;[0-9]{8}_[0-9]{2}:[0-9]{2};/" \
	"$work/out/meta/1.0/index-system" || die "the index line is not the shape ImageIndex parses"
printf "end to end: image built, contract check passed, index line ok\n"

# The qemu-user smoke: the image binaries run (aarch64 user emulation, no host binfmt).
command -v qemu-aarch64 >/dev/null \
	|| die "qemu-aarch64 is missing: the smoke cannot prove the musl binaries run"
smoke=$work/smoke
mkdir -p "$smoke"
tar -xJf "$dir"/rootfs.tar.xz -C "$smoke"
got=$(qemu-aarch64 -L "$smoke" "$smoke/bin/busybox" uname -m)
[ "$got" = aarch64 ] || die "the image busybox runs as $got, not aarch64"
printf "end to end: qemu-user smoke ok (%s)\n" "$got"

# Edge: an unknown channel is refused with the probed channels named.
if bash image/build-image.sh --channel v99.99 --out "$work/out-red" > "$work/red-build.log" 2>&1; then
	die "build-image.sh accepted the unknown channel v99.99"
fi
grep -q "no such release repository" "$work/red-build.log" \
	|| die "the unknown-channel failure names nothing: $(tail -1 "$work/red-build.log")"
printf "edge: unknown channel refused ok\n"

printf "l36 tests passed\n"