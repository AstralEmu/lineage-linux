#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Run a command in an arm64 rootfs on the Android device, as root.
#
# A mount made under a shared mount is copied into every peer namespace, init's
# included, and its unmount propagates the same way: one cleanup failure then
# damages the running system. Android's toybox cannot change mount propagation
# (no --make-rprivate, no unshare --propagation), so this script runs itself
# through gpu/mountns, which creates a private mount namespace first. Here it
# refuses to go on if a mount is still shared, and unmounts what it mounted on
# any exit.
# usage: device-chroot.sh <rootfs> <command> [args...]
set -eu
here=$(dirname "$0")
[ $# -gt 1 ] || { echo "error: no command" >&2; exit 2; }
[ -x "$here/mountns" ] || { echo "error: $here/mountns is missing" >&2; exit 2; }

# The whole argument list goes through the namespace helper unchanged.
if [ "${L1_IN_NS:-}" != 1 ]; then
    L1_IN_NS=1 exec "$here/mountns" /system/bin/sh "$0" "$@"
fi
root=$1
shift
if grep -q ' shared:' /proc/self/mountinfo; then
    echo "error: a mount is still shared; the mounts would reach init's namespace" >&2
    exit 1
fi

mkdir -p "$root/dev" "$root/proc" "$root/sys"
mounted=
# Called through the traps below, which shellcheck cannot follow.
# shellcheck disable=SC2329
cleanup() {
    rc=$?
    for d in $mounted; do
        umount "$d" || umount -l "$d" || { echo "error: $d stays mounted" >&2; rc=1; }
    done
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
add() { mounted="$1 $mounted"; }

mount --bind /dev "$root/dev"; add "$root/dev"
mount -t proc proc "$root/proc"; add "$root/proc"
mount --bind /sys "$root/sys"; add "$root/sys"

status=0
chroot "$root" /usr/bin/env -i HOME=/root LANG=C.UTF-8 \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin "$@" || status=$?
exit "$status"
