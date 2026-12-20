#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The filesystems module: the contract, the vold patch set and its pin, the
# kernel fragment and the ntfs3 sepolicy type. Offline; a synced tree on this
# host replays the vold patch against its checkout.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
TMPDIR=${TMPDIR:-$HOME/.cache/linux-android/tmp}
mkdir -p "$TMPDIR"
export TMPDIR
work=$(mktemp -d "$TMPDIR/filesystems-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }

# The contract declares the module; the registry, the patch sets and the
# generated manifest check out.
python3 "$root/tools/module_registry.py" check >/dev/null \
    || die "module_registry.py refused the contract"
python3 "$root/tools/patchset.py" check --contract "$root/contract/interfaces.json" >/dev/null \
    || die "patchset.py refused the patch sets"
python3 "$root/tools/local_manifest.py" --module filesystems --check >/dev/null \
    || die "local_manifest.py refused the filesystems manifest"

# The kernel fragment: exactly the options the feature needs, all built in.
fragment=$root/modules/filesystems/overlay/kernel/filesystems.config
[ -f "$fragment" ] || die "overlay/kernel/filesystems.config is missing"
for want in CONFIG_BTRFS_FS=y CONFIG_BTRFS_FS_POSIX_ACL=y \
        CONFIG_NTFS3_FS=y CONFIG_NTFS3_LZX_XPRESS=y CONFIG_NTFS3_FS_POSIX_ACL=y; do
    has "$fragment" "$want" "filesystems.config"
done
if grep -Eq '^CONFIG_[A-Z0-9_]+=m$' "$fragment"; then
    die "filesystems.config builds an option as a module, which the vendor_dlkm lists would never load"
fi

# The sepolicy type and the genfscon label the build compiles (tk-dd0d7d design).
te=$root/modules/filesystems/overlay/sepolicy/filesystems_ntfs3.te
has "$te" 'type filesystems_ntfs3, sdcard_type, fs_type, mlstrustedobject;' 'filesystems_ntfs3.te'
has "$root/modules/filesystems/overlay/sepolicy/genfs_contexts" 'genfscon ntfs3 / u:object_r:filesystems_ntfs3:s0' 'genfs_contexts'

# The vold patch: the content the ROM build ran (tk-dd0d7d).
patch=$root/modules/filesystems/patches/vold/0001-mount-btrfs-and-ntfs3-volumes.patch
[ -s "$patch" ] || die "the vold patch is missing"
for file in fs/Btrfs.cpp fs/Btrfs.h fs/Ntfs.cpp model/PublicVolume.cpp Utils.cpp Android.bp; do
    grep -Eq "^(---|\+\+\+) [ab]/$file\$" "$patch" || die "the vold patch does not touch $file"
done
has "$patch" 'mount(source.c_str(), target.c_str(), "btrfs"' 'patch (btrfs mount)'
has "$patch" 'mount(source.c_str(), target.c_str(), "ntfs3"' 'patch (ntfs3 mount)'
has "$patch" 'ret = btrfs::Mount(mDevPath, mRawPath);' 'patch (PublicVolume dispatch)'
has "$patch" 'supported.append("ntfs\n")' 'patch (ntfs3 answers the ntfs type)'
has "$patch" 'lchown(path.c_str(), AID_MEDIA_RW, AID_MEDIA_RW)' 'patch (the portable owner)'
has "$patch" 'S_ISGID' 'patch (directories carry the group to new files)'
# A btrfs volume keeps the ownership written outside Android: the mount
# normalises every entry, adds the group bits and keeps the group on
# directories, so files created later stay reachable.
lacks "$patch" 'chown(target.c_str()' 'patch (the root alone is not enough)'

# The contract pins vold at the commit the patch was written and proven against.
vold_pin=98ced3cebfbd68ac216f0ed2a13e450fe237363c
grep -Fq "\"commit\": \"$vold_pin\"" "$root/contract/interfaces.json" \
    || die "the contract does not pin vold at $vold_pin"

# The README states the kernel sources are required for the fragment.
has "$root/modules/filesystems/README.md" 'kernel sources are required' 'README.md'

# With the synced tree of a build on this host: the vold checkout takes the patch.
tree=${LINUX_ANDROID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android}/tree
if [ -e "$tree/system/vold/.git" ]; then
    if git -C "$tree/system/vold" apply --check "$patch" 2>/dev/null; then
        :
    elif git -C "$tree/system/vold" apply --check --reverse "$patch" 2>/dev/null; then
        echo "the vold patch is already applied to $tree/system/vold"
    else
        die "the vold patch no longer applies to $tree/system/vold: regenerate it from the synced tree"
    fi
else
    echo "synced sources absent: the vold patch was not checked against them"
fi

echo "filesystems tests passed"
