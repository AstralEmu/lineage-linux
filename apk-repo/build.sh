#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Build and sign the Astraloid Steam apk repository inside an Alpine container.
# Runs as root in the throw-away container of .github/workflows/apk-repo.yml:
#   build.sh <repository-dir> <output-dir> <srcdest> <keys-dir>
# <keys-dir> is read-only and holds linux-android.rsa (private) and linux-android.rsa.pub.
# Every package and APKINDEX.tar.gz is signed with that key; a missing key,
# an unsigned package or a failed signature check stops the build. The result
# is <output-dir>/site/apk/aarch64/ (APKINDEX.tar.gz and .apk files) plus the
# public key at <output-dir>/site/apk/linux-android.rsa.pub, the tree deployed to
# https://astralemu.github.io/lineage-linux/apk/<arch>/
set -eu

if [ "$#" -ne 4 ]; then
	echo "usage: $0 <repository-dir> <output-dir> <srcdest> <keys-dir>" >&2
	exit 2
fi
repo=$1
out=$2
srcdest=$3
keys=$4

# The tools the turnip-kgsl recipe (L55) and the pc-auth recipe (L67) build with:
# abuild runs with -d, which installs no makedepends, so the build inputs are
# preinstalled here.
apk add --no-cache --quiet alpine-sdk sudo python3 meson ninja bison flex py3-mako py3-yaml py3-packaging libdrm-dev zlib-dev glslang expat-dev wayland-dev wayland-protocols libxcb-dev libx11-dev libxshmfence-dev libxext-dev libxfixes-dev libxrandr-dev linux-pam-dev git patch

for key in linux-android.rsa linux-android.rsa.pub; do
	if [ ! -s "$keys/$key" ]; then
		echo "error: signing key $keys/$key is missing or empty; refusing to build an unsigned repository" >&2
		exit 1
	fi
done

work=/work
rm -rf "$work" "$out/repodest" "$out/site"
# abuild derives the repository name from the directory that holds the package
# directories: /work/apk/<pkg>/APKBUILD deploys to $REPODEST/apk/aarch64/.
recipes="$work/apk"
mkdir -p "$recipes" "$out/repodest" "$out/site" "$srcdest"
cp "$repo/apk-repo/apkrepo.py" "$work/"
# pc-auth rides the list: the image asks it for the PAM module of sudo (L67).
for pkg in fex-emu steam-runtime-arm64 steam turnip-kgsl pc-auth; do
	mkdir -p "$recipes/$pkg"
	cp -a "$repo/apk-repo/$pkg/." "$recipes/$pkg/"
done

if ! id builder >/dev/null 2>&1; then
	adduser -D builder
fi
echo "builder ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/builder
chmod 440 /etc/sudoers.d/builder

install -d -m 700 -o builder -g builder /home/builder/.keys
install -m 600 -o builder -g builder "$keys/linux-android.rsa" /home/builder/.keys/linux-android.rsa
install -m 644 -o builder -g builder "$keys/linux-android.rsa.pub" /home/builder/.keys/linux-android.rsa.pub
install -d /etc/apk/keys
install -m 644 "$keys/linux-android.rsa.pub" /etc/apk/keys/linux-android.rsa.pub
chown -R builder:builder "$work" "$out/repodest" "$srcdest"

run_builder() {
	su -s /bin/sh builder -c "HOME=/home/builder $1"
}

export PACKAGER="Astraloid apk repository <apk-repo@astraloid.invalid>"
run_builder "python3 $work/apkrepo.py resolve $recipes $srcdest"

# abuild must not run with -q: quiet mode swallows the "Build complete" message
# and the repository-index messages, so a failure after "Create &lt;pkg&gt;.apk"
# cannot be diagnosed from the job log.
for pkg in fex-emu steam-runtime-arm64 steam turnip-kgsl pc-auth; do
	echo "==> building $pkg"
	run_builder "cd $recipes/$pkg && SRCDEST=$srcdest REPODEST=$out/repodest PACKAGER_PRIVKEY=/home/builder/.keys/linux-android.rsa PACKAGER_PUBKEY=/home/builder/.keys/linux-android.rsa.pub abuild -d"
done

apk_dir="$out/repodest/apk/aarch64"
if [ ! -d "$apk_dir" ]; then
	echo "error: abuild did not produce $apk_dir" >&2
	exit 1
fi
run_builder "python3 $work/apkrepo.py index $apk_dir /home/builder/.keys/linux-android.rsa /home/builder/.keys/linux-android.rsa.pub"

count=0
for package in "$apk_dir"/*.apk; do
	[ -e "$package" ] || continue
	count=$((count + 1))
	apk verify "$package" >/dev/null || { echo "error: $package is not validly signed" >&2; exit 1; }
done
[ "$count" -eq 5 ] || { echo "error: expected 5 packages, found $count" >&2; exit 1; }
apk verify "$apk_dir/APKINDEX.tar.gz" >/dev/null || { echo "error: APKINDEX.tar.gz is not validly signed" >&2; exit 1; }

mkdir -p "$out/site/apk/aarch64"
cp "$apk_dir/APKINDEX.tar.gz" "$apk_dir"/*.apk "$out/site/apk/aarch64/"
install -m 644 /home/builder/.keys/linux-android.rsa.pub "$out/site/apk/linux-android.rsa.pub"
echo "==> signed repository ready in $out/site/apk/aarch64"
