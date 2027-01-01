#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The contract check of the built rootfs image (L36). One argument: a directory holding
# rootfs.tar.xz (+ SHA256SUMS). Unpacks it and checks:
#   - /sbin/init is the symlink to systemd, musl is the libc, no glibc loader is present;
#   - the apk world, the repositories of the channel and the keys of both servers;
#   - the paths the container contract names (contract/interfaces.json, PcTerminal containerd).
# Every check prints one "ok <name>" line; a failure prints its reason and fails the run.
set -euo pipefail
die() { printf "verify-image: %s\n" "$*" >&2; exit 1; }
ok() { printf "ok %s\n" "$1"; }
(( $# == 1 )) || die "usage: verify-image.sh <image dir>"
img=$(cd "$1" && pwd)
[ -s "$img/rootfs.tar.xz" ] || die "$img/rootfs.tar.xz is missing"
[ -f "$img/SHA256SUMS" ] || die "$img/SHA256SUMS is missing"
(cd "$img" && sha256sum --check --strict SHA256SUMS) \
	|| die "the checksums of $img do not match: rootfs.tar.xz was modified or truncated"
ok checksums
work=$(mktemp -d "${TMPDIR:-/tmp}/verify-image.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/root"
tar -xJf "$img/rootfs.tar.xz" -C "$work/root"
init=$(readlink -f "$work/root/sbin/init")
[[ $init = */systemd/systemd ]] || die "/sbin/init points at $init, not at systemd"
[ -x "$work/root/usr/lib/systemd/systemd" ] || die "the systemd binary is missing"
ok init-systemd
[ -e "$work/root/lib/ld-musl-aarch64.so.1" ] \
	|| die "the musl loader of aarch64 (lib/ld-musl-aarch64.so.1) is missing"
[ ! -e "$work/root/usr/lib/ld-linux-aarch64.so.1" ] \
	|| die "a glibc loader is present: the image is not musl"
ok musl-aarch64
world=$work/root/etc/apk/world
grep -qx "postmarketos-base-systemd" "$world" \
	|| die "the world does not carry postmarketos-base-systemd: systemd is not installed"
grep -qx "alpine-base" "$world" || die "the world does not carry alpine-base"
grep -qx "flatpak" "$world" \
	|| die "the world does not carry flatpak: the fallback of the app store (L60) is missing"
grep -qx "discover-backend-flatpak" "$world" \
	|| die "the world does not carry discover-backend-flatpak: the fallback backend of L60 is missing"
ok world
repos=$work/root/etc/apk/repositories
grep -Eq "^https?://[^ ]*postmarketos[^ ]*/$" "$repos" \
	|| die "the pmOS repository is not in /etc/apk/repositories"
grep -Eq "^https?://[^ ]*extra-repos/systemd[^ ]*/$" "$repos" \
	|| die "the pmOS systemd repository is not in /etc/apk/repositories"
main_repo=$(grep -E "^https?://[^ ]*alpine[^ ]*/main/" "$repos" || true)
community_repo=$(grep -E "^https?://[^ ]*alpine[^ ]*/community/" "$repos" || true)
[ -n "$main_repo" ] && [ -n "$community_repo" ] \
	|| die "the Alpine repositories are not in /etc/apk/repositories"
ok repositories
[ -f "$work/root/etc/apk/keys/build.postmarketos.org.rsa.pub" ] \
	|| die "the postmarketOS key is not in etc/apk/keys"
first_alpine_key=$(find "$work/root/etc/apk/keys" -name "alpine-devel*" -print -quit)
[ -n "$first_alpine_key" ] || die "the Alpine keys are not in etc/apk/keys"
ok keys
grep -Fq "/run/pc-wayland" "$work/root/usr/lib/tmpfiles.d/30-pc-containerd.conf" \
	|| die "tmpfiles.d does not create /run/pc-wayland (the runtime-dir the daemon mounts)"
grep -Fq "/run/pc-x11" "$work/root/usr/lib/tmpfiles.d/30-pc-containerd.conf" \
	|| die "tmpfiles.d does not create /run/pc-x11 (the mount point of the X11 bundle)"
ok container-dirs
sudoers=$work/root/etc/sudoers.d/50-pc-auth
[ -f "$sudoers" ] || die "the sudoers of the container user is missing (etc/sudoers.d/50-pc-auth)"
grep -Fq '%sudo ALL=(ALL) ALL' "$sudoers" \
	|| die "the group rule of sudoers is not the authenticated one (L67)"
grep -Fq "Defaults timestamp_timeout=0" "$sudoers" \
	|| die "sudo caches the authorisation: one approval must stand for one command (timestamp_timeout=0)"
grep -Fq "Defaults passwd_tries=1" "$sudoers" \
	|| die "sudo retries the prompt: one device prompt per command, no retry loop (passwd_tries=1)"
if grep -rqI 'NOPASSWD\|!authenticate' "$work/root/etc/sudoers" "$work/root/etc/sudoers.d" 2>/dev/null; then
	die "a passwordless rule remains in the sudoers of the image"
fi
pamconf=$work/root/etc/pam.d/sudo
[ -f "$pamconf" ] || die "the PAM stack of sudo is missing (etc/pam.d/sudo)"
grep -Eq '^auth[[:space:]]+required[[:space:]]+pam_pc_auth\.so[[:space:]]*$' "$pamconf" \
	|| die "the PAM stack of sudo does not require pam_pc_auth.so"
[ -f "$work/root/usr/lib/security/pam_pc_auth.so" ] \
	|| die "the pc-auth PAM module is missing from the image (usr/lib/security/pam_pc_auth.so)"
rootpw=$(awk -F: '$1 == "root" { print $2 }' "$work/root/etc/shadow" 2>/dev/null)
[ -n "$rootpw" ] || die "root's shadow entry is missing"
case $rootpw in
	'!'*|'*'*) ;;
	*) die "root's shadow carries a usable password; the container keeps it locked" ;;
esac
ok sudo-auth

# ---- pkexec answered by the device credential (L69) ---------------------------------------
grep -qx "polkit" "$world" || die "polkit is not in the apk world (L69)"
ok polkit-package
pamconf=$work/root/etc/pam.d/polkit-1
[ -f "$pamconf" ] || die "the PAM stack of polkit-1 is missing (etc/pam.d/polkit-1)"
[ -f "$work/root/usr/lib/pam.d/polkit-1" ] ||
	die "the vendor polkit-1 stack is gone: usr/lib/pam.d/polkit-1 must stay in place (L69)"
cmp -s "$pamconf" "$work/root/etc/pam.d/sudo" \
	|| die "the PAM stack of polkit-1 is not exactly the pam-sudo stack (L69)"
if grep -Eq 'pam_unix|include|substack' "$pamconf"; then
	die "the PAM stack of polkit-1 leaks a vendor module (pam_unix/include/substack)"
fi
ok polkit-pam
rules_dir=$work/root/etc/polkit-1/rules.d
rulefile=$rules_dir/00-pc-auth.rules
[ -f "$rulefile" ] || die "the pc-auth rules are missing (etc/polkit-1/rules.d/00-pc-auth.rules)"
first_rule=$(find "$rules_dir" -maxdepth 1 -type f -printf '%f\n' | LC_ALL=C sort | head -n 1)
[ "$first_rule" = 00-pc-auth.rules ] ||
	die "00-pc-auth.rules does not sort first in etc/polkit-1/rules.d"
pcgid=$(awk -F: '$1 == "polkitd" { print $3 }' "$work/root/etc/group")
[ -n "$pcgid" ] || die "the image has no polkitd group (L69)"
line=$(tar --numeric-owner -tvJf "$img/rootfs.tar.xz" 2>/dev/null | grep -F './etc/polkit-1/rules.d/00-pc-auth.rules' | head -n 1)
[ -n "$line" ] || die "00-pc-auth.rules is absent from the archive"
gid=$(printf '%s\n' "$line" | awk '{ split($2, a, "/"); print a[2] }')
mode=$(printf '%s\n' "$line" | awk '{ print substr($1, 2, 9) }')
[ "$gid" = "$pcgid" ] || die "00-pc-auth.rules is not owned by the polkitd group (gid $gid, want $pcgid)"
[ "$mode" = "rw-r-----" ] || die "00-pc-auth.rules is not 0640 (mode $mode)"
ok polkit-rules
python3 - "$work/root" "$rulefile" <<'PY'
import glob, sys, xml.etree.ElementTree as ET
root, rulefile = sys.argv[1], sys.argv[2]
rules = open(rulefile, encoding="utf-8").read()
missed = set()
for path in sorted(glob.glob(root + "/usr/share/polkit-1/actions/*.policy")):
    for action in ET.parse(path).getroot().iter("action"):
        action_id = action.get("id")
        for defaults in action.iter("defaults"):
            for value in defaults:
                if value.text and value.text.strip().endswith("_keep") \
                        and action_id not in rules:
                    missed.add(action_id)
if missed:
    print("uncovered *_keep actions: " + ", ".join(sorted(missed)), file=sys.stderr)
    sys.exit(1)
PY
grep -Fq '"org.freedesktop.policykit.exec": 1' "$rulefile" ||
	die "the rules do not force a fresh auth on org.freedesktop.policykit.exec"
ok polkit-keep
while IFS= read -r answerer; do
	[ "$answerer" = "$rulefile" ] ||
		die "another polkit rules file answers org.freedesktop.policykit.exec: ${answerer#"$work/root/"} (L69)"
done < <(grep -rFl 'org.freedesktop.policykit.exec' "$rules_dir" "$work/root/usr/share/polkit-1/rules.d")
ok polkit-rules-single
enabled_socket=$(find "$work/root/etc/systemd/system" "$work/root/usr/lib/systemd/system" \
	-name 'polkit-agent-helper.socket' -type l 2>/dev/null)
[ -z "$enabled_socket" ] || die "polkit-agent-helper.socket is enabled (L69)"
ok polkit-agent-socket
if [ -x "$work/root/usr/bin/pkttyagent" ]; then
	ok pkttyagent
else
	printf "verify-image: pkttyagent is not in the image (console pkexec needs an agent)\n" >&2
fi
grep -Eq 'ID_LIKE="?alpine' "$work/root/etc/os-release" || die "the os-release is not Alpine based"
[ -f "$work/root/etc/machine-id" ] || die "etc/machine-id is missing (systemd firstboot needs it)"
ok os-release

# ---- the app store: discover apk-first, Flatpak as the fallback (L60) --------------------
flatpak_repo=$work/root/var/lib/flatpak/repo/config
[ -s "$flatpak_repo" ] \
	|| die "the flatpak system repository of the image holds no config: the Flathub remote is not configured"
grep -qF '[remote "flathub"]' "$flatpak_repo" \
	|| die "the Flathub remote is not recorded in the flatpak repository config"
grep -q '^url=' "$flatpak_repo" || die "the flathub remote of the image carries no url"
ok flathub
[ -x "$work/root/usr/libexec/apk-first-filter" ] \
	|| die "the apk-first filter of the image is missing or not executable"
for unit in apk-first-filter.service apk-first-filter.path; do
	[ -f "$work/root/usr/lib/systemd/system/$unit" ] \
		|| die "the $unit unit of the image is missing"
done
if grep -q '%ARCH%' "$work/root/usr/lib/systemd/system/apk-first-filter.path"; then
	die "the arch of the apk-first path unit was not resolved at build time"
fi
for unit in service path; do
	want="../../../usr/lib/systemd/system/apk-first-filter.$unit"
	got=$(readlink "$work/root/etc/systemd/system/multi-user.target.wants/apk-first-filter.$unit" 2>/dev/null || :)
	[ "$got" = "$want" ] || die "multi-user does not enable apk-first-filter.$unit (wants: $got)"
done
ok apk-first
printf "verify-image: %s\n" "$img"
