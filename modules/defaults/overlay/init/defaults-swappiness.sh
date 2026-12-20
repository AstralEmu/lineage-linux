#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# vm.swappiness at every boot. The vendor post-boot script also writes it (its
# value runs first and this one wins); the boot_completed trigger covers a tree
# without that script. The value is vm_swappiness of
# /vendor/etc/defaults/options.conf (a vendor process does not read the system
# partitions, so the product fragment installs the conf on both); a conf
# without the key, or a read-only
# /proc/sys path, is skipped with a log line: the boot keeps the vendor value.
# DEFAULTS_OPTIONS and DEFAULTS_PROC relocate both paths (tests); the defaults
# stay the fixed paths.
CONF=${DEFAULTS_OPTIONS:-/vendor/etc/defaults/options.conf}
PROC=${DEFAULTS_PROC:-/proc/sys/vm/swappiness}

value=
if [ -r "$CONF" ]; then
    value=$(sed -n 's/^vm_swappiness=//p' "$CONF" | head -n 1)
fi
case $value in
    ''|*[!0-9]*)
        echo "defaults-swappiness: no vm_swappiness value in $CONF" >&2
        exit 0
        ;;
esac
if [ ! -w "$PROC" ]; then
    echo "defaults-swappiness: $PROC is not writable" >&2
    exit 0
fi
echo "$value" > "$PROC"
