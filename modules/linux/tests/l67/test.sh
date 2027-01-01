#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L67: sudo is authorised by the human of the device, through PcTerminal (the device credential).
# Three layers:
#   - static: the artifacts on the tree (authenticated sudoers, PAM stack, pc-auth package, the
#     broker and the prompt, both delivered as PcTerminal patches);
#   - the PAM module, compiled on this host with stub PAM headers and driven by a fake pc-auth
#     broker over a socket: nominal, edge (not_visible, no_lock_screen, rate_limited) and error
#     (nonce mismatch, hang-up, broken reply) paths;
#   - image/verify-image.sh against built image fixtures: the passwordless shape refused, the
#     authenticated one accepted.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
die() { printf 'FAIL: %s
' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { grep -Fq -- "$2" "$1" && die "$3: '$2' is present" || true; }

# ---- static: the image asks, it never grants ------------------------------------------------
has "$root/image/build-image.sh" "'%sudo ALL=(ALL) ALL'" "the authenticated sudoers rule"
has "$root/image/build-image.sh" "Defaults timestamp_timeout=0" "one credential per command"
lacks "$root/image/build-image.sh" "NOPASSWD: ALL" "no passwordless sudo line in the image build"
has "$root/image/gen_steps.py" "50-pc-auth" "the sudoers installed as /etc/sudoers.d/50-pc-auth"
has "$root/image/gen_steps.py" "pam-sudo -O /build/etc/pam.d/sudo" "the sudo PAM stack installed"
has "$root/image/build-image.sh" "auth required pam_pc_auth.so" "the sudo PAM stack requires the module"
has "$root/image/verify-image.sh" "pam_pc_auth.so" "verify-image asserts the PAM module"
has "$root/image/verify-image.sh" "timestamp_timeout=0" "verify-image asserts one credential per command"
lacks "$root/image/verify-image.sh" "NOPASSWD: ALL" "verify-image refuses the passwordless rule now"
# The builder of the apk repository keeps its chroot sudoers: build infra, out of scope (L67).
has "$root/apk-repo/build.sh" "builder ALL=(ALL) NOPASSWD: ALL" "the apk-repo builder keeps its chroot sudoers"

# ---- static: the pc-auth package ------------------------------------------------------------
[ -f "$root/apk-repo/pc-auth/APKBUILD" ] || die "apk-repo/pc-auth/APKBUILD is missing"
[ -f "$root/apk-repo/pc-auth/pam_pc_auth.c" ] || die "apk-repo/pc-auth/pam_pc_auth.c is missing"
has "$root/apk-repo/pc-auth/APKBUILD" 'depends="linux-pam"' "the package depends on linux-pam"
has "$root/apk-repo/pc-auth/APKBUILD" "pam_pc_auth.so" "the package installs the module"
has "$root/apk-repo/pc-auth/APKBUILD" "-Wall -Wextra -Werror" "the module builds with -Wall -Wextra -Werror"
has "$root/apk-repo/build.sh" " pc-auth" "the apk repository builds pc-auth"

# ---- static: the broker and the prompt, delivered as PcTerminal patches ---------------------
patches="$root/modules/linux/patches/PcTerminal"
broker=$(grep -rl -- "socket pc-auth stream 0666 root system" "$patches" | head -1)
[ -n "$broker" ] || die "no PcTerminal patch adds the pc-auth init socket"
for piece in "containerd/src/auth.c" "containerd/tests/test_auth.c" "tests/test_auth.py" \
	"auth_serve" "/dev/socket/pc-auth" "containerd/src/mounts.c" "auth_request" "auth_result" \
	"AUTH_READ_DEADLINE_MS" "turn_away" "SO_RCVTIMEO" "pc_auth_socket"; do
	grep -q -- "$piece" "$broker" || die "the broker patch does not carry $piece"
done
app=$(grep -rl -- "TerminalAuthPolicy" "$patches" | head -1)
[ -n "$app" ] || die "no PcTerminal patch carries TerminalAuthPolicy"
for piece in "BiometricPrompt" "isDeviceSecure" "auth_result" "TerminalAuthTest"; do
	grep -q -- "$piece" "$app" || die "the app patch does not carry $piece"
done
# The label of the socket is its own type, not the daemon's control socket type (review 3).
if grep -E '^\+/dev/socket/pc-auth +u:object_r:pc_containerd_socket' "$broker" >/dev/null; then
	die "pc-auth carries the type of the control socket"
fi
grep -Eq '^\+/dev/socket/pc-auth +u:object_r:pc_auth_socket:s0' "$broker" \
	|| die "the broker patch does not label /dev/socket/pc-auth as pc_auth_socket"
platform=$(grep -l -- "type pc_auth_socket" "$root"/modules/linux/platform-patches/*.patch | head -1)
[ -n "$platform" ] || die "no platform patch declares the type pc_auth_socket"
grep -Eq '^\+type pc_auth_socket, file_type, coredomain_socket, mlstrustedobject;' "$platform" \
	|| die "pc_auth_socket is not declared as a socket file type"
grep -Eq '^\+allow pc_containerd pc_auth_socket:sock_file \{ append getattr read write \};' "$platform" \
	|| die "the daemon has no grant on its own pc-auth socket type"
# No allow rule beyond the daemon's own socket: the console avc is quoted before any other (review 7).
[ "$(grep -c '^+allow ' "$platform")" = 1 ] || die "the platform patch of pc_auth_socket carries more than the one grant"
# The module bounds its own wait and is never configured to trust a local server.
has "$root/apk-repo/pc-auth/pam_pc_auth.c" "if (setsockopt(" "the module checks its socket option"
has "$root/apk-repo/pc-auth/pam_pc_auth.c" "SO_PEERCRED" "the module reads the peer of the server"
lacks "$root/apk-repo/pc-auth/APKBUILD" "PC_AUTH_TEST_ALLOW_LOCAL_PEER" "the package build never trusts a local server"
has "$root/image/build-image.sh" "Defaults passwd_tries=1" "one prompt per sudo, no retry loop"
has "$root/image/verify-image.sh" "passwd_tries=1" "verify-image asserts the single try"
printf 'l67: static artifacts ok
'

# ---- behavioural: the PAM module on this host -----------------------------------------------
work=$(mktemp -d "${TMPDIR:-/tmp}/l67.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/stub/security"
{
	printf '#pragma once
'
	printf '#define PAM_SUCCESS 0
#define PAM_AUTH_ERR 6
#define PAM_IGNORE 25
#define PAM_TTY 3
'
	printf 'typedef struct pam_handle pam_handle_t;
'
	printf 'int pam_get_item(const pam_handle_t *pamh, int item_type, const void **item);
'
} > "$work/stub/security/pam_appl.h"
{
	printf '#pragma once
'
	printf '#ifndef PAM_SM_AUTH
#define PAM_SM_AUTH 1
#endif
#ifndef PAM_SM_SETCRED
#define PAM_SM_SETCRED 1
#endif
'
	printf 'int pam_sm_authenticate(pam_handle_t *pamh, int flags, int argc, const char **argv);
'
	printf 'int pam_sm_setcred(pam_handle_t *pamh, int flags, int argc, const char **argv);
'
} > "$work/stub/security/pam_modules.h"
# Two builds of the module: the host fake broker lives in this very pid namespace, which the
# shipped module refuses by design (review 5), so the cases that need an approving local
# broker run on a build that says so on its command line; one strict build is the shipped
# behaviour and has its own case.
cc -O1 -g -Wall -Wextra -Werror -std=gnu11 -DPC_AUTH_TEST_ALLOW_LOCAL_PEER -I"$work/stub" -o "$work/pam_test" \
	"$root/modules/linux/tests/l67/driver.c" "$root/apk-repo/pc-auth/pam_pc_auth.c" \
	|| die "pam_pc_auth.c does not compile with -Wall -Wextra -Werror"
cc -O1 -g -Wall -Wextra -Werror -std=gnu11 -I"$work/stub" -o "$work/pam_test_strict" \
	"$root/modules/linux/tests/l67/driver.c" "$root/apk-repo/pc-auth/pam_pc_auth.c" \
	|| die "the shipped build of pam_pc_auth.c does not compile with -Wall -Wextra -Werror"
check_case() { # <case> <expected exit> [tty] [expected tty]
	if [ -n "$tty" ]; then L67_TTY="$tty" bash -c '' ; fi  # env below, no shell trickery: see run_case
	:
}
run_case() { # <name> <case> <expected exit code> [tty]
	# The helper carries the whole orchestration of the case: it binds, serves, drives the
	# module and compares, bounded by the response timeout of the module. Neither a sleep
	# nor a per-case wait lands here (a child's sleep is refused; a fork loop spins).
	local name=$1
	local command_case=$2
	local want=$3
	local tty=${4:-}
	set +e
	L67_EXPECT_TTY="${tty}" python3 "$root/modules/linux/tests/l67/broker_once.py" \
		"$work/pam_test" "$work/auth.sock" "$command_case" "$want" "${tty:-}"
	local code=$?
	set -e
	[ "$code" = 0 ] || die "$name: the case failed (see the lines above)"
}

run_case "one approval answers PAM_SUCCESS" nominal 0 /dev/pts/7 /dev/pts/7
run_case "no tty still works" nominal 0
run_case "not_visible is refused" not_visible 6 /dev/pts/7 /dev/pts/7
run_case "no_lock_screen is refused" no_lock_screen 6 /dev/pts/7 /dev/pts/7
run_case "rate_limited is refused" rate_limited 6 /dev/pts/7 /dev/pts/7
run_case "timeout is refused" timeout 6 /dev/pts/7 /dev/pts/7
run_case "a nonce mismatch is refused" mismatch 6 /dev/pts/7 /dev/pts/7
run_case "a broken reply is refused" broken 6 /dev/pts/7 /dev/pts/7
run_case "a hung-up broker is refused" hangup 6 /dev/pts/7 /dev/pts/7
# The shipped module: a server visible in the pid namespace of the container is no broker (the
# daemon is outside it, SO_PEERCRED pid 0). The approving fake is refused and told nothing.
# The shipped module: a server visible in the pid namespace of the container is no broker (the
# daemon is outside it, SO_PEERCRED pid 0). The approving fake is refused and told nothing.
if ! L67_EXPECT_TTY=/dev/pts/7 python3 "$root/modules/linux/tests/l67/broker_once.py" \
	"$work/pam_test_strict" "$work/auth.sock" local_peer 6 /dev/pts/7; then
	die "a server inside the container pid namespace was served"
fi
printf 'l67 module: a local-pid-namespace server is refused
'
L67_TTY=/dev/pts/7 "$work/pam_test" socket=/nonexistent/auth.sock && \
	die "an unreachable socket answered PAM_SUCCESS" || printf 'l67 module: unreachable socket refused
'

# ---- behavioural: the daemon on this host ---------------------------------------------------
# The host tests that start the real pc-containerd (its protocol: test_daemon.py; the sudo
# broker: test_auth.py), on the pin with every PcTerminal patch applied, as l6 builds it. Both
# hand the daemon its sockets the way init does: a descriptor published as ANDROID_SOCKET_<name>
# with every non-alphanumeric character of the name as "_" (system/core/init/service_utils.cpp,
# Descriptor::Publish), so a daemon that reads another name fails here and not on the console.
read -r url commit < <(python3 - "$root/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
)
[ -n "${url:-}" ] && [ -n "${commit:-}" ] || die "the contract has no PcTerminal pin"
cache=${L67_CACHE:-${L6_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l6}}/PcTerminal
if [ ! -d "$cache/.git" ]; then
	mkdir -p "$cache"
	git -C "$cache" init -q
	git -C "$cache" fetch -q --depth 1 "$url" "$commit"
	git -C "$cache" checkout -q FETCH_HEAD
fi
[ "$(git -C "$cache" rev-parse HEAD)" = "$commit" ] || die "$cache is not at the pin $commit"
cp -a "$cache" "$work/tree"
for patch in "$root"/modules/linux/patches/PcTerminal/*.patch; do
	git -C "$work/tree" apply "$patch" || die "$(basename "$patch") does not apply to the pin"
done
mapfile -t core < <(cd "$work/tree/containerd" && find src -name '*.c' ! -name main.c | sort)
# The flags of the pin's own Makefile (-O1 -g -Wall -Wextra -Werror -std=gnu11) plus -U_FORTIFY_SOURCE.
# Ubuntu's gcc adds -D_FORTIFY_SOURCE=3 to every optimised build; glibc then marks fchmodat, read,
# sethostname and the buffer of realpath, and the best-effort calls of the pin (inroot.c, server.c,
# session.c, sysops_linux.c, util.c, devices.c, hostdev.c) stop the build under -Werror, with and
# without our patches (the pin alone fails on the same calls). The binary is a test build that
# never ships and the device builds the daemon with Soong (clang, bionic), so the hardening macro
# of the host libc is switched off here; every warning of -Wall -Wextra stays an error.
(cd "$work/tree/containerd" && mkdir -p build \
	&& cc -O1 -g -Wall -Wextra -Werror -std=gnu11 -U_FORTIFY_SOURCE -Isrc -o build/pc-containerd src/main.c "${core[@]}" -lzstd) \
	|| die "the patched daemon does not build"
daemon_log=$work/daemon-tests.log
(cd "$work/tree/containerd" && python3 -m unittest -v tests.test_daemon tests.test_auth) > "$daemon_log" 2>&1 \
	|| { cat "$daemon_log" >&2; die "the daemon host tests failed"; }
# The two init-socket tests on their own, and none of them skipped: a skipped test is no proof.
init_log=$work/init-socket-tests.log
(cd "$work/tree/containerd" && python3 -m unittest tests.test_daemon.InitSocketTest tests.test_auth.InitSocketTest) \
	> "$init_log" 2>&1 || { cat "$init_log" >&2; die "an init-socket test failed"; }
grep -q '^Ran 2 tests' "$init_log" || { cat "$init_log" >&2; die "the two init-socket tests did not both run"; }
grep -qx 'OK' "$init_log" || { cat "$init_log" >&2; die "an init-socket test was skipped"; }
printf 'l67 daemon: the host tests pass, the sockets init creates included\n'

# ---- verify-image.sh against built fixtures -------------------------------------------------
fixture_root() { # <root> a well-formed image tree with the authenticated sudo; mirrors the
	# fixture of tests/l36 so the same checks of the delivered script pass
	local r=$1
	mkdir -p "$r/sbin" "$r/usr/lib/systemd" "$r/usr/lib/systemd/system" "$r/lib" \
		"$r/etc/apk/keys" "$r/usr/lib/tmpfiles.d" "$r/etc/sudoers.d" \
		"$r/var/lib/flatpak/repo" "$r/usr/libexec" \
		"$r/etc/systemd/system/multi-user.target.wants" \
		"$r/etc/pam.d" "$r/usr/lib/security"
	ln -sf /usr/lib/systemd/systemd "$r/sbin/init"
	touch "$r/usr/lib/systemd/systemd"; chmod +x "$r/usr/lib/systemd/systemd"
	: > "$r/lib/ld-musl-aarch64.so.1"
	printf 'alpine-base\npostmarketos-base-systemd\nbash\nflatpak\ndiscover-backend-flatpak\n' > "$r/etc/apk/world"
	printf 'https://dl-cdn.alpinelinux.org/alpine/v3.25/main/\nhttps://dl-cdn.alpinelinux.org/alpine/v3.25/community/\n' \
		> "$r/etc/apk/repositories"
	printf 'https://mirror.nura.eco/postmarketos/v26.12/\nhttps://mirror.nura.eco/postmarketos/extra-repos/systemd/v26.12/\n' \
		>> "$r/etc/apk/repositories"
	: > "$r/etc/apk/keys/build.postmarketos.org.rsa.pub"
	: > "$r/etc/apk/keys/alpine-devel@lists.alpinelinux.org-66ba20fe.rsa.pub"
	printf 'd /run/pc-wayland 0777 root root -\nd /run/pc-x11 0777 root root -\n' \
		> "$r/usr/lib/tmpfiles.d/30-pc-containerd.conf"
	{
		printf '%s\n' '%sudo ALL=(ALL) ALL'
		printf '%s\n' 'Defaults timestamp_timeout=0'
		printf '%s\n' 'Defaults passwd_tries=1'
	} > "$r/etc/sudoers.d/50-pc-auth"
	printf '%s\n' '#%PAM-1.0' 'auth required pam_pc_auth.so' 'account required pam_permit.so' \
		'password required pam_deny.so' 'session required pam_permit.so' > "$r/etc/pam.d/sudo"
	: > "$r/usr/lib/security/pam_pc_auth.so"
	printf 'root:!::0:::::\n' > "$r/etc/shadow"
	printf 'ID=nura\nID_LIKE=alpine\n' > "$r/etc/os-release"
	: > "$r/etc/machine-id"
	printf '[remote "flathub"]\nurl=https://dl.flathub.org/repo/\n' > "$r/var/lib/flatpak/repo/config"
	: > "$r/usr/libexec/apk-first-filter"
	: > "$r/usr/lib/systemd/system/apk-first-filter.service"
	printf 'ExecStart=/usr/libexec/apk-first-filter\n' > "$r/usr/lib/systemd/system/apk-first-filter.service"
	: > "$r/usr/lib/systemd/system/apk-first-filter.path"
	printf 'PathChanged=/var/lib/flatpak/appstream/flathub/aarch64\nUnit=apk-first-filter.service\n' \
		> "$r/usr/lib/systemd/system/apk-first-filter.path"
	chmod +x "$r/usr/libexec/apk-first-filter"
	ln -sf ../../../usr/lib/systemd/system/apk-first-filter.service \
		"$r/etc/systemd/system/multi-user.target.wants/apk-first-filter.service"
	ln -sf ../../../usr/lib/systemd/system/apk-first-filter.path \
		"$r/etc/systemd/system/multi-user.target.wants/apk-first-filter.path"
	# L69: pkexec is answered by the device credential too, and the delivered verify-image.sh
	# refuses an image without it. Static stand-ins of what gen_steps.polkit_config writes (the
	# real step runs inside alpine in tests/l69, which also mutates every one of these pieces):
	# polkit in the world, the polkit-1 stack byte-equal to the sudo stack, the vendor stack left
	# in place, the rules file first in the directory with its *_keep action covered and
	# policykit.exec forced fresh, and the polkitd group that owns it (0640) in the archive.
	mkdir -p "$r/usr/lib/pam.d" "$r/etc/polkit-1/rules.d" "$r/usr/share/polkit-1/rules.d" \
		"$r/usr/share/polkit-1/actions"
	printf 'polkit\n' >> "$r/etc/apk/world"
	cp "$r/etc/pam.d/sudo" "$r/etc/pam.d/polkit-1"
	printf '%s\n' '#%PAM-1.0' 'auth required pam_unix.so' 'account required pam_unix.so' \
		'password required pam_unix.so' 'session required pam_unix.so' > "$r/usr/lib/pam.d/polkit-1"
	printf 'root:x:0:\npolkitd:x:115:\n' > "$r/etc/group"
	printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' '<policyconfig>' '  <action id="org.pc.dev.keep">' \
		'    <description>fixture</description>' '    <message>fixture</message>' '    <defaults>' \
		'      <allow_any>auth_admin_keep</allow_any>' '      <allow_inactive>auth_admin_keep</allow_inactive>' \
		'      <allow_active>auth_admin_keep</allow_active>' '    </defaults>' '  </action>' \
		'</policyconfig>' > "$r/usr/share/polkit-1/actions/org.pc.dev.policy"
	printf '%s\n' 'polkit.addAdminRule(function(action, subject) {' '  return ["unix-group:sudo"];' '});' \
		'polkit.addRule(function(action, subject) {' \
		'  var fresh = {"org.freedesktop.policykit.exec": 1, "org.pc.dev.keep": 1};' \
		'  if (fresh[action.id]) { return polkit.Result.AUTH_ADMIN; }' '});' \
		> "$r/etc/polkit-1/rules.d/00-pc-auth.rules"
	chmod 0640 "$r/etc/polkit-1/rules.d/00-pc-auth.rules"
}

pack() { # <root> <image dir>: every file owned by root:polkitd (gid 115, the fixture's etc/group)
	mkdir -p "$2"
	tar --owner=0 --group=115 --numeric-owner -C "$1" -c . | xz -T0 > "$2/rootfs.tar.xz"
	(cd "$2" && sha256sum rootfs.tar.xz > SHA256SUMS)
}
expect_refused() { # <name> <dir> <fragment of the refusal>: it must be refused for THIS defect
	if bash "$root/image/verify-image.sh" "$2" > "$work/red.log" 2>&1; then
		die "verify-image.sh accepted the broken image: $1"
	fi
	grep -Fq -- "$3" "$work/red.log" \
		|| { cat "$work/red.log" >&2; die "verify-image.sh refused '$1' for another reason (wanted: $3)"; }
	printf 'l67 verify-image: %s refused
' "$1"
}
rootfx="$work/fxroot"; fixture_root "$rootfx"
goodimg="$work/img-good"; pack "$rootfx" "$goodimg"
bash "$root/image/verify-image.sh" "$goodimg" > /dev/null || die "verify-image refused the authenticated image"
printf 'l67 verify-image: the authenticated image accepted
'

nopass="$work/img-nopass"; cp -a "$rootfx" "$nopass"
printf '%s
' '%sudo ALL=(ALL) NOPASSWD: ALL' > "$nopass/etc/sudoers.d/50-pc-auth"
pack "$nopass" "$nopass.img"; expect_refused "the passwordless sudoers" "$nopass.img" "is not the authenticated one (L67)"

nover="$work/img-no-timestamp"; cp -a "$rootfx" "$nover"
sed -i '/timestamp_timeout/d' "$nover/etc/sudoers.d/50-pc-auth"
pack "$nover" "$nover.img"; expect_refused "sudo caching" "$nover.img" "sudo caches the authorisation"

notries="$work/img-tries"; cp -a "$rootfx" "$notries"
sed -i '/passwd_tries/d' "$notries/etc/sudoers.d/50-pc-auth"
pack "$notries" "$notries.img"; expect_refused "a sudo that retries the prompt" "$notries.img" "sudo retries the prompt"

nomod="$work/img-no-module"; cp -a "$rootfx" "$nomod"
rm "$nomod/usr/lib/security/pam_pc_auth.so"
pack "$nomod" "$nomod.img"; expect_refused "the missing PAM module" "$nomod.img" "pc-auth PAM module is missing"

suff="$work/img-sufficient"; cp -a "$rootfx" "$suff"
sed -i 's/auth required/auth sufficient/' "$suff/etc/pam.d/sudo"
pack "$suff" "$suff.img"; expect_refused "a sufficient (skippable) module" "$suff.img" "does not require pam_pc_auth.so"

rootpw="$work/img-rootpw"; cp -a "$rootfx" "$rootpw"
printf 'root:!:0:::::' > "$rootpw/etc/shadow"
python3 - "$rootpw/etc/shadow" <<'PY'
import sys
open(sys.argv[1], "w").write("root:" + chr(36) + "6" + "\\$" + "x\\$" + "y::0:::::\n")
PY
pack "$rootpw" "$rootpw.img"; expect_refused "a usable root password" "$rootpw.img" "usable password"

printf 'l67: all green
'
