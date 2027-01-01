#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L69: pkexec is answered by the device credential, exactly like sudo (L67). The facts this
# suite proved on the polkit the pmOS v26.12 channel resolves (polkit-128 of Alpine 3.25,
# probed in alpine:3.25):
#   - the first matching rule wins: /etc/polkit-1/rules.d is scanned before
#     /usr/share/polkit-1/rules.d, and inside a directory the lexicographically first file wins,
#     so 00-pc-auth.rules beats a later YES file wherever that YES ships;
#   - a rule returning AUTH_ADMIN replaces a *_keep implicit: polkitd's own debug log computes
#     polkit.result=auth_admin without the retains_authorization_after_challenge marker, so
#     nothing of the vendor *_keep caching applies;
#   - pkexec is setuid root and answers its own authentication agent through PAM, while a
#     registered external agent (pkttyagent) is refused when no tty exists: the device prompt
#     of the image rides PAM, which is where the pc-auth module lives.
# Layers: tree anchors, the real gen_steps.py generator executed inside alpine:3.25 against a
# fixture rootfs that image/verify-image.sh accepts and refuses per mutation, and the live
# polkitd/pkexec/pam_pc_auth/broker chain in the same image.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { if grep -Fq -- "$2" "$1"; then die "$3: '$2' is present"; fi; }

# ---- static: everything the image build writes and asserts ---------------------------------
has "$root/image/build-image.sh" 'pc-auth,polkit"' "the image packages carry polkit"
has "$root/image/gen_steps.py" 'pam-sudo -O /build/etc/pam.d/polkit-1' "the polkit-1 stack is the pam-sudo stack"
has "$root/image/gen_steps.py" 'polkit_config' "the polkit step is its own function"
has "$root/image/gen_steps.py" '00-pc-auth.rules' "the rules file of polkit is written"
has "$root/image/gen_steps.py" 'addAdminRule' 'the rules file carries addAdminRule'
has "$root/image/gen_steps.py" 'unix-group:sudo' "the administrators are the sudo group"
has "$root/image/gen_steps.py" 'AUTH_ADMIN' "the rules answer AUTH_ADMIN"
has "$root/image/gen_steps.py" 'if __name__ == "__main__":' "gen_steps imports without running main"
has "$root/image/gen_steps.py" 'chmod 0640' "the rules file lands 0640"
has "$root/image/gen_steps.py" 'polkitd' "the rules file belongs to the polkitd group"
lacks "$root/image/gen_steps.py" 'polkit.Result.YES' "the rules never answer YES"
has "$root/image/verify-image.sh" 'polkit-1 is not exactly the pam-sudo stack' "verify-image refuses a diverging polkit-1 stack"
has "$root/image/verify-image.sh" 'leaks a vendor module' "verify-image refuses pam_unix/include in the stack"
has "$root/image/verify-image.sh" '00-pc-auth.rules does not sort first' "verify-image asserts the sorting position"
has "$root/image/verify-image.sh" '_keep' "verify-image re-derives the keep coverage"
has "$root/image/verify-image.sh" 'another polkit rules file answers' "verify-image refuses a second exec answerer"
has "$root/image/verify-image.sh" 'polkit-agent-helper.socket is enabled' "verify-image refuses an enabled helper socket"
has "$root/image/verify-image.sh" 'pkttyagent' "verify-image reports the agent presence"
has "$root/modules/linux/tests/l69/inside.sh" 'polkit\56result=auth_admin' "the live probes read the engine's own computation"
printf 'l69: static artifacts ok\n'

# ---- the fixture: gen_steps's own polkit step executed in alpine:3.25, then verify-image ----
work=$(mktemp -d "${TMPDIR:-/tmp}/l69.XXXXXX")
srv=
trap 'kill "$srv" 2>/dev/null; rm -rf -- "$work"' EXIT
# The share the real step wgets from: the snippet polkit_config built above names this base.
python3 -m http.server 18080 --bind 127.0.0.1 --directory "$work" >/dev/null 2>&1 &
srv=$!
# Bounded wait on the share port: no fd is left over, the subshell closes its own copy.
n=0; until (exec 3<>/dev/tcp/127.0.0.1/18080) 2>/dev/null; do
	n=$((n + 1)); [ "$n" -gt 300 ] && die "the share server did not open"
done
engine=
for candidate in podman docker; do
	command -v "$candidate" >/dev/null 2>&1 && { engine=$candidate; break; }
done
[ -n "$engine" ] || die 'podman or docker is required for the l69 polkit probes'
# The pairing of the pmOS v26.12 channel (channels.cfg branch_aports=3.25-stable): polkit-128.
img=docker.io/library/alpine:3.25

# The share file build-image.sh serves: replay its own pam-sudo block, so the fixture
# carries the stack bytes of the tree, not a copy that can drift.
mkdir -p "$work/share"
end=$(grep -nF "} > \"\$share/pam-sudo\"" "$root/image/build-image.sh" | cut -d: -f1) \
	|| die 'the pam-sudo block of build-image.sh is gone'
start=$(sed -n "1,${end}p" "$root/image/build-image.sh" | grep -n '^{$' | tail -1 | cut -d: -f1) \
	|| die 'the pam-sudo block of build-image.sh has no opening brace'
( share=$work/share sh -c "$(sed -n "${start},${end}p" "$root/image/build-image.sh")" ) \
	|| die 'the replayed pam-sudo block failed'
[ -s "$work/share/pam-sudo" ] || die 'the replay produced no pam-sudo share file'

# A fixture rootfs the shape of the image: the L67 pieces plus the polkit ones.
fxroot=$work/fxroot
mkdir -p "$fxroot/sbin" "$fxroot/usr/lib/systemd" "$fxroot/usr/lib/systemd/system" "$fxroot/lib" \
	"$fxroot/etc/apk/keys" "$fxroot/usr/lib/tmpfiles.d" "$fxroot/etc/sudoers.d" "$fxroot/etc/pam.d" \
	"$fxroot/usr/lib/security" "$fxroot/usr/lib/pam.d" "$fxroot/etc/polkit-1/rules.d" \
	"$fxroot/usr/share/polkit-1/rules.d" "$fxroot/usr/share/polkit-1/actions" \
	"$fxroot/var/lib/flatpak/repo" "$fxroot/usr/libexec" \
	"$fxroot/etc/systemd/system/multi-user.target.wants"
ln -sf /usr/lib/systemd/systemd "$fxroot/sbin/init"
touch "$fxroot/usr/lib/systemd/systemd"; chmod +x "$fxroot/usr/lib/systemd/systemd"
: > "$fxroot/lib/ld-musl-aarch64.so.1"
printf 'alpine-base\npostmarketos-base-systemd\nbash\nflatpak\ndiscover-backend-flatpak\npolkit\n' \
	> "$fxroot/etc/apk/world"
printf 'https://dl-cdn.alpinelinux.org/alpine/v3.25/main/\nhttps://dl-cdn.alpinelinux.org/alpine/v3.25/community/\n' \
	> "$fxroot/etc/apk/repositories"
printf 'https://mirror.nura.eco/postmarketos/v26.12/\nhttps://mirror.nura.eco/postmarketos/extra-repos/systemd/v26.12/\n' \
	>> "$fxroot/etc/apk/repositories"
: > "$fxroot/etc/apk/keys/build.postmarketos.org.rsa.pub"
: > "$fxroot/etc/apk/keys/alpine-devel@lists.alpinelinux.org-66ba20fe.rsa.pub"
printf 'd /run/pc-wayland 0777 root root -\nd /run/pc-x11 0777 root root -\n' \
	> "$fxroot/usr/lib/tmpfiles.d/30-pc-containerd.conf"
{
	printf '%s\n' '%sudo ALL=(ALL) ALL'
	printf '%s\n' 'Defaults timestamp_timeout=0'
	printf '%s\n' 'Defaults passwd_tries=1'
} > "$fxroot/etc/sudoers.d/50-pc-auth"
cp "$work/share/pam-sudo" "$fxroot/etc/pam.d/sudo"
: > "$fxroot/usr/lib/security/pam_pc_auth.so"
printf 'root:!::0:::::\n' > "$fxroot/etc/shadow"
printf 'ID=nura\nID_LIKE=alpine\n' > "$fxroot/etc/os-release"
: > "$fxroot/etc/machine-id"
printf '[remote "flathub"]\nurl=https://dl.flathub.org/repo/\n' > "$fxroot/var/lib/flatpak/repo/config"
: > "$fxroot/usr/libexec/apk-first-filter"
: > "$fxroot/usr/lib/systemd/system/apk-first-filter.service"
printf 'ExecStart=/usr/libexec/apk-first-filter\n' > "$fxroot/usr/lib/systemd/system/apk-first-filter.service"
: > "$fxroot/usr/lib/systemd/system/apk-first-filter.path"
printf 'PathChanged=/var/lib/flatpak/appstream/flathub/aarch64\nUnit=apk-first-filter.service\n' \
	> "$fxroot/usr/lib/systemd/system/apk-first-filter.path"
chmod +x "$fxroot/usr/libexec/apk-first-filter"
ln -sf ../../../usr/lib/systemd/system/apk-first-filter.service \
	"$fxroot/etc/systemd/system/multi-user.target.wants/apk-first-filter.service"
ln -sf ../../../usr/lib/systemd/system/apk-first-filter.path \
	"$fxroot/etc/systemd/system/multi-user.target.wants/apk-first-filter.path"
printf 'root:x:0:\npolkitd:x:115:\n' > "$fxroot/etc/group"
# The vendor stack the polkit package leaves in place (the pmOS systemd fork ships it): the
# fixture mirrors it so the shadowing check of verify-image has something to refuse.
printf '%s\n' '#%PAM-1.0' 'auth required pam_unix.so' 'account required pam_unix.so' \
	'password required pam_unix.so' 'session required pam_unix.so' > "$fxroot/usr/lib/pam.d/polkit-1"
# Two fixture actions: one the vendor would cache (auth_admin_keep), one it never caches.
cat > "$fxroot/usr/share/polkit-1/actions/org.pc.dev.policy" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC "-// freedesktop//DTD polkit Policy Configuration 1.0//EN"
 "http://www.freedesktop.org/software/polkit/policyconfig-1.dtd">
<policyconfig>
  <action id="org.pc.dev.keep">
    <description>fixture</description>
    <message>fixture</message>
    <defaults>
      <allow_any>auth_admin_keep</allow_any>
      <allow_inactive>auth_admin_keep</allow_inactive>
      <allow_active>auth_admin_keep</allow_active>
    </defaults>
  </action>
  <action id="org.pc.dev.plain">
    <description>fixture</description>
    <message>fixture</message>
    <defaults>
      <allow_any>auth_admin</allow_any>
      <allow_inactive>auth_admin</allow_inactive>
      <allow_active>auth_admin</allow_active>
    </defaults>
  </action>
</policyconfig>
EOF

# The real generator: gen_steps.polkit_config, executed in the container against the fixture.
python3 - "$root/image/gen_steps.py" > "$work/polkit-config.sh" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("gen_steps", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
snippet = module.polkit_config("http://127.0.0.1:18080")
print(snippet[2:] if snippet.startswith("; ") else snippet)
PY
[ -s "$work/polkit-config.sh" ] || die 'gen_steps.polkit_config produced an empty step'
"$engine" run --rm --network host -v "$root:/src:ro" -v "$work:/l69" -v "$fxroot:/build" \
	"$img" sh -c '
	apk add -q --no-cache polkit dbus shadow >/dev/null 2>&1
	sh /l69/polkit-config.sh
	[ -f /build/etc/pam.d/polkit-1 ] || { echo "the polkit-1 stack did not land"; exit 1; }
	[ -f /build/etc/polkit-1/rules.d/00-pc-auth.rules ] || { echo "the rules file did not land"; exit 1; }
	grep -q "org.pc.dev.keep" /build/etc/polkit-1/rules.d/00-pc-auth.rules \
		|| { echo "the generated rules lack the fixture keep action"; exit 1; }
	' || die 'the real gen_steps polkit step failed inside the container'
cmp -s "$fxroot/etc/pam.d/polkit-1" "$fxroot/etc/pam.d/sudo" \
	|| die 'the generated polkit-1 stack is not the pam-sudo stack'
printf 'l69: the real gen_steps polkit step produced the fixture files\n'

pack() { # <root> <image dir> <rules gid>
	mkdir -p "$2"
	tar --owner=0 --group="$3" --numeric-owner -C "$1" -c . | xz -T0 > "$2/rootfs.tar.xz"
	(cd "$2" && sha256sum rootfs.tar.xz > SHA256SUMS)
}
expect_refused() { # <name> <dir>
	if bash "$root/image/verify-image.sh" "$2" > "$work/red.log" 2>&1; then
		die "verify-image.sh accepted the broken image: $1"
	fi
	printf 'l69 verify-image: %s refused\n' "$1"
}
fximg=$work/img-good; pack "$fxroot" "$fximg" 115
bash "$root/image/verify-image.sh" "$fximg" > "$work/verify-good.log" 2>&1 \
	|| { cat "$work/verify-good.log" >&2; die 'verify-image refused the polkit fixture'; }
printf 'l69 verify-image: the polkit fixture accepted\n'

noPol="$work/img-nopolkit"; cp -a "$fxroot" "$noPol"
sed -i '/^polkit$/d' "$noPol/etc/apk/world"
pack "$noPol" "$noPol.img" 115; expect_refused 'a world without polkit' "$noPol.img"

divStack="$work/img-diverging"; cp -a "$fxroot" "$divStack"
sed -i 's/^auth required/auth sufficient/' "$divStack/etc/pam.d/polkit-1"
pack "$divStack" "$divStack.img" 115; expect_refused 'a diverging polkit-1 stack' "$divStack.img"

vendorLeak="$work/img-vendorleak"; cp -a "$fxroot" "$vendorLeak"
printf '%s\n' '-' 'auth optional pam_permit.so' >> "$vendorLeak/etc/pam.d/polkit-1"
pack "$vendorLeak" "$vendorLeak.img" 115; expect_refused 'a stack leaking extra modules' "$vendorLeak.img"

noVendor="$work/img-novendor"; cp -a "$fxroot" "$noVendor"
rm "$noVendor/usr/lib/pam.d/polkit-1"
pack "$noVendor" "$noVendor.img" 115; expect_refused 'a dropped vendor polkit-1 stack' "$noVendor.img"

noRules="$work/img-norules"; cp -a "$fxroot" "$noRules"
rm "$noRules/etc/polkit-1/rules.d/00-pc-auth.rules"
pack "$noRules" "$noRules.img" 115; expect_refused 'a missing rules file' "$noRules.img"

lateRules="$work/img-late"; cp -a "$fxroot" "$lateRules"
mv "$lateRules/etc/polkit-1/rules.d/00-pc-auth.rules" "$lateRules/etc/polkit-1/rules.d/50-pc-auth.rules"
pack "$lateRules" "$lateRules.img" 115; expect_refused 'a rules file that no longer sorts first' "$lateRules.img"

wrongOwner="$work/img-owner"; cp -a "$fxroot" "$wrongOwner"
pack "$wrongOwner" "$wrongOwner.img" 0; expect_refused 'a rules file off the polkitd group' "$wrongOwner.img"
looseMode="$work/img-mode"; cp -a "$fxroot" "$looseMode"
chmod 0644 "$looseMode/etc/polkit-1/rules.d/00-pc-auth.rules"
pack "$looseMode" "$looseMode.img" 115; expect_refused 'a world-readable rules file' "$looseMode.img"

uncovered="$work/img-uncovered"; cp -a "$fxroot" "$uncovered"
printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' '<policyconfig>' '  <action id="org.pc.extra.cached">' \
	'    <description>extra</description>' '    <message>extra</message>' '    <defaults>' \
	'      <allow_any>auth_admin_keep</allow_any>' '      <allow_inactive>auth_admin_keep</allow_inactive>' \
	'      <allow_active>auth_admin_keep</allow_active>' '    </defaults>' '  </action>' \
	'</policyconfig>' > "$uncovered/usr/share/polkit-1/actions/org.pc.extra.policy"
pack "$uncovered" "$uncovered.img" 115; expect_refused 'an uncovered keep action' "$uncovered.img"

noExec="$work/img-noexec"; cp -a "$fxroot" "$noExec"
sed -i '/org.freedesktop.policykit.exec/d' "$noExec/etc/polkit-1/rules.d/00-pc-auth.rules"
pack "$noExec" "$noExec.img" 115; expect_refused 'the rules losing policykit.exec' "$noExec.img"

second="$work/img-second"; cp -a "$fxroot" "$second"
printf '%s\n' 'polkit.addRule(function(action, subject) {' \
	'  if (action.id == "org.freedesktop.policykit.exec") { return polkit.Result.YES; }' \
	'});' > "$second/usr/share/polkit-1/rules.d/50-evil.rules"
pack "$second" "$second.img" 115; expect_refused 'a second rules file answering policykit.exec' "$second.img"

sockOn="$work/img-socket"; cp -a "$fxroot" "$sockOn"
: > "$sockOn/usr/lib/systemd/system/polkit-agent-helper.socket"
ln -sf /usr/lib/systemd/system/polkit-agent-helper.socket \
	"$sockOn/etc/systemd/system/multi-user.target.wants/polkit-agent-helper.socket"
pack "$sockOn" "$sockOn.img" 115; expect_refused 'an enabled polkit-agent-helper.socket' "$sockOn.img"

# ---- live: the polkitd/pkexec/pam chain of the image, in the same alpine -------------------
cp "$root/modules/linux/tests/l69/shim.sh" "$root/modules/linux/tests/l69/broker_pkexec.py" "$work/"
"$engine" run --rm --network host -v "$root:/src:ro" -v "$work:/l69" "$img" sh /src/modules/linux/tests/l69/inside.sh \
	|| die 'the live polkit probes failed inside the container'

printf 'l69: all green\n'
