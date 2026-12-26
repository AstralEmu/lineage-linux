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

# The vendor post-boot chain (init.kernel.post_boot.sh and the per-SoC
# post_boot scripts it calls) writes swappiness and the CPU governors and sets
# vendor.post_boot.parsed only after those writes (ROM cfaedd4: the governor
# writes, then setprop at the end of the script), so the property is the
# vendor's own completion signal, readable where the init.svc.* status of the
# same chain is refused (a platform-private type: the ROM refused it to the
# helper's domain and the governor daemon, permissive=0, tk-ef0a60). The
# property is polled first and the kernel-post-boot state keeps the same
# bounded wait as the fallback for trees without it; on time out the value
# stays untouched.
slept=0
while :; do
    [ "$(getprop vendor.post_boot.parsed)" = 1 ] && break
    [ "$(getprop init.svc.kernel-post-boot)" = stopped ] && break
    if [ "$slept" -ge 120 ]; then
        log -t defaults-swappiness "kernel-post-boot never stopped; swappiness left untouched"
        exit 1
    fi
    sleep 1
    slept=$((slept + 1))
done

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
