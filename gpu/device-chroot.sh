#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Run a command in an arm64 rootfs on the Android device, as root.
# The mounts it makes live in a private mount namespace and are unmounted on the
# way out. unshare copies the shared flags of the mounts it inherits, and a mount
# under a shared mount propagates to its peers, so the root is made private first:
# without that, the mounts reappear in init's namespace.
# usage: device-chroot.sh <rootfs> <command> [args...]
set -eu
if [ "${L1_IN_NS:-}" != 1 ]; then
    L1_IN_NS=1 exec unshare -m sh "$0" "$@"
fi
root=$1
shift
[ $# -gt 0 ] || { echo "error: no command" >&2; exit 2; }

mount --make-rprivate /
if awk '/ shared:/ { found = 1 } END { exit !found }' /proc/self/mountinfo; then
    echo "error: a mount is still shared; the mounts would reach init's namespace" >&2
    exit 1
fi

# Unmounted in reverse order of mounting, on any exit.
mounted=
# Called through the traps below, which shellcheck cannot follow.
# shellcheck disable=SC2329
cleanup() {
    for d in $mounted; do
        umount "$d" 2>/dev/null || umount -l "$d" 2>/dev/null || true
    done
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
add() { mounted="$1 $mounted"; }

mount -o rbind /dev "$root/dev"; add "$root/dev"
mount -t proc proc "$root/proc"; add "$root/proc"
mount -o rbind /sys "$root/sys"; add "$root/sys"

status=0
chroot "$root" /usr/bin/env -i HOME=/root LANG=C.UTF-8 \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin "$@" || status=$?
exit "$status"
