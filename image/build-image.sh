#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L36: build the arm64 rootfs image the container runs: postmarketOS/Alpine with systemd.
#
# postmarketOS ships no container rootfs (images.linuxcontainers.org carries Debian and
# friends only), so the image is assembled here:
#   - a real aarch64 VM (qemu-system-aarch64, the Alpine netboot system of the channel)
#     runs the assembly natively: the aarch64 package scripts and the systemd presets need
#     an aarch64 kernel, and the host must not be touched (no binfmt_misc entry,
#     no privileged container - the permission gate refuses both);
#   - apk-tools 3 installs alpine-base plus the postmarketOS systemd base and the
#     container packages from the pmOS release channel whose pairing with an Alpine
#     release channels.cfg of pmaports states;
#   - the streamed tar is compressed by the VM (xz -1, the 9p stream stays small) and it lays the image server files of PcTerminal
#     out (core/src/org/lineageos/pcterminal/core/ImageIndex.kt):
#     out/meta/1.0/index-system lines and
#     out/images/<distro>/<release>/<arch>/<variant>/<serial>/{rootfs.tar.xz,SHA256SUMS}.
#
# usage: build-image.sh [--out DIR] [--channel NAME] [--packages LIST]
#                       [--apk-repo URL --apk-repo-key URL [--apk-repo-key-name NAME]]
#                       [--cache DIR] [--boot-timeout S]
# Tools needed on the host: qemu-system-aarch64, python3, git, curl, xz, tar, sha256sum.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
die() { printf "build-image: %s\n" "$*" >&2; exit 1; }
say() { printf "build-image: %s\n" "$*"; }

# ---- defaults ----------------------------------------------------------------------------
out_dir=$root/out/pc-image
channel_arg=
packages_postmarketos() { # the packages of the image; alpine-base is the floor of them
	printf "alpine-base,postmarketos-base-systemd,postmarketos-keys,bash,shadow,sudo,dbus,dbus-broker"
}
packages_graphics() { # L55: the Vulkan stack of the containers. turnip-kgsl rides the project
	# apk repository below, so it joins the list only when that repository is
	# enabled: apk refuses a package that none of the enabled repositories serves
	printf "vulkan-loader,vulkan-tools"
}
packages_appstore() { # L38: the app store slice; discover and its native apk backend come from Alpine v3.25 community
	# (the pairing of the pmOS v26.12 channel, channels.cfg branch_aports=3.25-stable).
	# No PackageKit: no packagekit* is served by pmOS v26.12 or Alpine v3.25 (grepped 2026-12-22);
	# discover-backend-apk reads apk directly. The image deliberately ships no Flatpak and no Steam:
	# the app store of the image is discover over apk and the project apk repository below.
	printf "discover,discover-backend-apk"
}
packages=$(packages_postmarketos),$(packages_appstore),$(packages_graphics)
apk_repo=
apk_repo_key=
apk_repo_key_name=
contract_key_sha=
pmaports_commit=
apk_key_sha=
cache=${L36_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l36}
boot_timeout=420
pmos_mirror=https://mirror.nura.eco/postmarketos
alpine_mirror=https://dl-cdn.alpinelinux.org/alpine
while (( $# > 0 )); do
	case $1 in
		--out) out_dir=$2; shift 2 ;;
		--channel) channel_arg=$2; shift 2 ;;
		--packages) packages=$2; shift 2 ;;
		--apk-repo) apk_repo=$2; shift 2 ;;
		--apk-repo-key) apk_repo_key=$2; shift 2 ;;
		--apk-repo-key-name) apk_repo_key_name=$2; shift 2 ;;
		--cache) cache=$2; shift 2 ;;
		--boot-timeout) boot_timeout=$2; shift 2 ;;
		--) shift; break ;;
		*) die "unknown argument: $1" ;;
	esac
done

# ---- host tools --------------------------------------------------------------------------
for tool in qemu-system-aarch64 python3 git curl xz tar sha256sum; do
	command -v "$tool" >/dev/null || die "$tool is missing from the host (see the header of this script)"
done

# ---- the trust roots of the distribution, anchored in the contract (audit L61 3.2) ----
contract=$root/contract/interfaces.json
[ -s "$contract" ] \
	|| die "the contract $contract is missing: the build refuses to guess its trust roots"
apk_entry=$(python3 - "$contract" <<'PY'
import json, sys
try:
    entry = json.load(open(sys.argv[1]))["apk_repository"]
    for field in ("url", "key", "pubkey_sha256"):
        value = entry[field]
        if not isinstance(value, str):
            raise SystemExit(1)
        print(value)
except (OSError, ValueError, KeyError, TypeError):
    raise SystemExit(1)
PY
) || die "the contract carries no usable apk_repository entry (url, key, pubkey_sha256): audit L61 3.2"
contract_url=$(sed -n 1p <<<"$apk_entry")
contract_key=$(sed -n 2p <<<"$apk_entry")
contract_key_sha=$(sed -n 3p <<<"$apk_entry")
: "${apk_repo:=$contract_url}"
case $contract_url in
	https://*) ;;
	*) die "the contract apk_repository url must be https: $contract_url" ;;
esac

# ---- the channel: pairing with Alpine and reachability -----------------------------------
mkdir -p "$cache"
aports=$cache/pmaports
if [ ! -d "$aports/.git" ]; then
	git clone -q --depth 1 https://gitlab.postmarketos.org/postmarketOS/pmaports.git "$aports" \
		|| die "cannot fetch pmaports (the channels.cfg source) from gitlab.postmarketos.org"
else
	# The default branch of the upstream repository is not assumed: follow the checkout.
	aports_branch=$(git -C "$aports" rev-parse --abbrev-ref HEAD)
	git -C "$aports" fetch -q --depth 1 "origin" "+refs/heads/$aports_branch:refs/remotes/origin/$aports_branch" \
		|| die "cannot update the pmaports checkout"
	git -C "$aports" reset -q --hard "origin/$aports_branch"
fi
channels_cfg=$aports/channels.cfg
[ -s "$channels_cfg" ] || die "$channels_cfg is missing: the pmaports layout changed upstream"
read_channels() { # every "vN.NN" channel, newest first (sort -ruV), edge is not a release
	sed -n "s/^\[\(v[0-9]\{2\}\.[0-9]\{2\}\)\]$/\1/p" "$channels_cfg" | sort -ruV
}
alpine_dir_of() { # channels.cfg carries the pairing: channel -> mirrordir_alpine
	awk -F= -v ch="$1" '$0 == "[" ch "]" { f = 1; next } f && $1 == "mirrordir_alpine" { print $2; exit } f && /^\[/ { exit }' "$channels_cfg"
}
probe_code() { curl -s -o /dev/null -w "%{http_code}" --max-time 20 "$1"; }
channel=
if [ -n "$channel_arg" ]; then
	channel=$channel_arg
	code=$(probe_code "$pmos_mirror/$channel/aarch64/APKINDEX.tar.gz")
	[ "$code" = 200 ] || die "channel $channel answers $code: no such release repository on $pmos_mirror"
else
	saw=
	for c in $(read_channels); do
		code=$(probe_code "$pmos_mirror/$c/aarch64/APKINDEX.tar.gz")
		saw="$saw $c=$code"
		if [ "$code" = 200 ]; then channel=$c; break; fi
	done
	[ -n "$channel" ] || die "no pmOS release channel answered 200 (probed:$saw)"
	[ "$(printf "%s\n%s" "$channel" v25.06 | sort -V | head -1)" = v25.06 ] \
		|| die "the latest answering channel ($channel) is older than the floor of the ticket (v25.06): probed:$saw"
	say "channel: $channel (probed:$saw)"
fi
alpine_dir=$(alpine_dir_of "$channel")
[ -n "$alpine_dir" ] || die "channels.cfg pairs no Alpine release with the channel $channel"
say "alpine pairing: $channel -> $alpine_dir"

# ---- the repositories of this build (host probes; the VM reads the file we write) ---------
need=( \
	"$alpine_mirror/$alpine_dir/main/aarch64/APKINDEX.tar.gz" \
	"$alpine_mirror/$alpine_dir/community/aarch64/APKINDEX.tar.gz" \
	"$pmos_mirror/$channel/aarch64/APKINDEX.tar.gz" \
	"$pmos_mirror/extra-repos/systemd/$channel/aarch64/APKINDEX.tar.gz")
missed=
for u in "${need[@]}"; do
	[ "$(probe_code "$u")" = 200 ] || missed="$missed $u"
done
[ -z "$missed" ] || die "the release repositories of $channel are not complete, missing:$missed"

# ---- the extra apk repository (the packages of this project): enabled only when reachable, and
# with a key shipped when one is given, or the line stays a comment apk skips silently --------
apk_repo_policy=unused
if [ -n "$apk_repo" ]; then
	if [ "$(probe_code "$apk_repo/APKINDEX.tar.gz")" = 200 ]; then
		if [ -n "$apk_repo_key" ] && [ "$(probe_code "$apk_repo_key")" = 200 ]; then
			curl -sf --max-time 30 -o "$cache/apk-repo.pub" "$apk_repo_key"
			[ -s "$cache/apk-repo.pub" ] \
				|| die "the apk repository key answers empty: $apk_repo_key"
			apk_key_sha=$(sha256sum "$cache/apk-repo.pub" | cut -d" " -f1)
			[ "$apk_key_sha" = "$contract_key_sha" ] \
				|| die "the key of $apk_repo_key is not the one the contract pins: fetched sha256 $apk_key_sha, pinned sha256 ${contract_key_sha:-<empty>}; commit the fetched digest in contract/interfaces.json apk_repository.pubkey_sha256 only when it is the deliberate trust root (audit L61 3.2)"
			: "${apk_repo_key_name:=$contract_key}"
			apk_repo_policy=enabled
		else
			apk_repo_policy=index-ok-no-key
		fi
	else
		apk_repo_policy=not-published
	fi
fi
say "apk repository: $apk_repo_policy"
if [ "$apk_repo_policy" = enabled ]; then
	# The KGSL driver of the Adreno containers (L55)
	packages="$packages,turnip-kgsl"
fi

# ---- the key of the pmOS repositories: taken from the pmaports branch of the channel ------
git -C "$aports" fetch -q origin "+refs/heads/$channel:refs/remotes/origin/$channel" \
	|| die "cannot fetch the pmaports branch of the channel $channel"
pmaports_commit=$(git -C "$aports" rev-parse "origin/$channel") \
	|| die "cannot read the pmaports commit of the channel $channel"
previous_manifest=$out_dir/image-manifest.txt
previous_pmaports=
previous_channel=
if [ -s "$previous_manifest" ]; then
	previous_pmaports=$(sed -n "s/^pmaports=//p" "$previous_manifest")
	previous_channel=$(sed -n "s/^channel=//p" "$previous_manifest")
	if [ -n "$previous_pmaports" ] \
		&& { [ "$previous_pmaports" != "$pmaports_commit" ] || [ "$previous_channel" != "$channel" ]; }; then
		die "the pmaports trust root moved: the previous build of $out_dir recorded channel=$previous_channel pmaports=$previous_pmaports, this build would use channel=$channel pmaports=$pmaports_commit; the channel pairing and the pmOS key would silently re-base the trust root of the image, so refusing (audit L61 3.1): confirm the move by removing the pmaports= line from $previous_manifest and rebuilding"
	fi
fi
git -C "$aports" show "origin/$channel:main/postmarketos-keys/build.postmarketos.org.rsa.pub" \
	> "$cache/pmos.pub" 2>/dev/null \
	|| die "the pmaports branch $channel carries no postmarketos-keys key: the upstream layout changed"
[ -s "$cache/pmos.pub" ] || die "the postmarketOS key came out empty"

# ---- the Alpine netboot kernel of the pairing (the aarch64 system of the VM) -------------
nb=$cache/netboot
mkdir -p "$nb"
listing=$(curl -sf --max-time 60 "$alpine_mirror/$alpine_dir/releases/aarch64/") \
	|| die "cannot list $alpine_mirror/$alpine_dir/releases/aarch64"
minor=${alpine_dir#v}
nbtgz=$(printf "%s\n" "$listing" \
	| grep -oE "alpine-netboot-$minor\.[0-9]+-aarch64\.tar\.gz" | sort -uV | tail -1)
[ -n "$nbtgz" ] || die "no Alpine netboot archive for $alpine_dir in the release listing"
if [ ! -s "$nb/$nbtgz" ]; then
	curl -sf --max-time 240 -o "$nb/$nbtgz" "$alpine_mirror/$alpine_dir/releases/aarch64/$nbtgz" \
		|| die "cannot download $nbtgz"
fi
curl -sf --max-time 40 -o "$nb/$(basename "$nbtgz").sha256.new" \
	"$alpine_mirror/$alpine_dir/releases/aarch64/$nbtgz.sha256" \
	|| die "cannot download the checksum of $nbtgz"
(cd "$nb" && sha256sum --check --strict --quiet "$(basename "$nbtgz").sha256.new") \
	|| die "the checksum of $nbtgz does not match its published value"
say "netboot: $nbtgz checked"
tar -xzf "$nb/$nbtgz" -C "$nb" boot/vmlinuz-lts boot/initramfs-lts boot/modloop-lts
say "netboot kernel, initramfs and modloop extracted"

# ---- the side files the VM copies into the rootfs ----------------------------------------
share=$cache/share
rm -rf -- "$share"
mkdir -p "$share"
{
	printf "%s/%s/main/\n" "$alpine_mirror" "$alpine_dir"
	printf "%s/%s/community/\n" "$alpine_mirror" "$alpine_dir"
	printf "%s/%s/\n" "$pmos_mirror" "$channel"
	printf "%s/extra-repos/systemd/%s/\n" "$pmos_mirror" "$channel"
	if [ "$apk_repo_policy" = enabled ]; then printf "%s\n" "$apk_repo"; fi
	if [ "$apk_repo_policy" = not-published ] \
		|| [ "$apk_repo_policy" = index-ok-no-key ]; then
		printf "# %s (not enabled: %s)\n" "$apk_repo" "$apk_repo_policy"
	fi
} > "$share/repositories"
printf "d /run/pc-wayland 0777 root root -\nd /run/pc-x11 0777 root root -\n" \
	> "$share/tmpfiles-pc.conf"
printf '%s\n' '%sudo ALL=(ALL) NOPASSWD: ALL' > "$share/sudoers-pc"
cp "$cache/pmos.pub" "$share/pmos.pub"
[ "$apk_repo_policy" = enabled ] && cp "$cache/apk-repo.pub" "$share/apk-repo.pub"
date -u "+%Y-%m-%d %H:%M:%S" > "$share/hostdate"

# ---- steps ---------------------------------------------------------------------------------
port=$(( (RANDOM % 10000) + 30000 ))
(python3 -m http.server "$port" --bind 127.0.0.1 --directory "$cache" >/dev/null 2>&1) &
http_pid=$!
trap 'kill "$http_pid" 2>/dev/null || true' EXIT
export VM_SHARE=$share
python3 "$here/gen_steps.py" --out "$share/steps.json" \
	--packages "$packages" --http-base "http://10.0.2.2:$port"
log=$cache/vm-build.log
python3 "$here/vmdrive.py" "$nb/boot/vmlinuz-lts" "$nb/boot/initramfs-lts" \
	"$log" "$share/steps.json" "http://10.0.2.2:$port/netboot/boot/modloop-lts" "$boot_timeout"

# ---- the artifacts of the image server layout ---------------------------------------------
[ -s "$share/rootfs.tar.xz" ] || die "the VM build left no rootfs.tar.xz (see $log)"
serial=$(date -u +%Y%m%d_%H:%M)
img_dir=$out_dir/images/postmarketos/${channel#v}/arm64/default/$serial
mkdir -p "$img_dir"
mv "$share/rootfs.tar.xz" "$img_dir/rootfs.tar.xz"
(cd "$img_dir" && sha256sum rootfs.tar.xz > SHA256SUMS)
bash "$here/verify-image.sh" "$img_dir"
{
	printf "channel=%s\npmaports=%s\nalpine=%s\nserial=%s\n" "$channel" "$pmaports_commit" "$alpine_dir" "$serial"
	printf "packages=%s\nkey=%s\n" \
		"$(cat "$share/pkgcount")" "$(sha256sum "$cache/pmos.pub" | cut -d" " -f1)"
	printf "apk-repo=%s (%s)\n" "$apk_repo" "$apk_repo_policy"
	printf "apk-repo-key-sha256=%s\n" "$apk_key_sha"
	printf "distro=%s arch=arm64 variant=default\n" postmarketos
} > "$out_dir/image-manifest.txt"
mkdir -p "$out_dir/meta/1.0"
printf "postmarketos;%s;arm64;default;%s;/images/postmarketos/%s/arm64/default/%s/\n" \
	"${channel#v}" "$serial" "${channel#v}" "$serial" > "$out_dir/meta/1.0/index-system"
say "image: $img_dir/rootfs.tar.xz"
say "index line: $(cat "$out_dir/meta/1.0/index-system")"