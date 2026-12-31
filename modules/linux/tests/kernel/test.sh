#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L5: the container kernel fragment (user/pid namespaces, cgroup pids, Landlock,
# IPC namespaces through POSIX message queues: the kernel requirement (vintf)
# forbids the System V option) and the vendor module check.
#
# Offline: the fragment, the TARGET_KERNEL_CONFIG append and the install helper.
# With the synced sources on this host: the merge the build runs, out of tree, is
# replayed twice, without and with the fragment, and must turn the six options
# on without turning anything into a module.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
TMPDIR=${TMPDIR:-$HOME/.cache/linux-android/tmp}
mkdir -p "$TMPDIR"
export TMPDIR
work=$(mktemp -d "$TMPDIR/kernel-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }

fragment=$root/modules/linux/overlay/kernel/container.config
[ -f "$fragment" ] || die "modules/linux/overlay/kernel/container.config is missing"
for want in CONFIG_USER_NS=y CONFIG_PID_NS=y CONFIG_POSIX_MQUEUE=y CONFIG_IPC_NS=y \
        CONFIG_CGROUP_PIDS=y CONFIG_SECURITY_LANDLOCK=y; do
    has "$fragment" "$want" "container.config"
done
if grep -q '^CONFIG_SYSVIPC' "$fragment"; then
    die "container.config sets CONFIG_SYSVIPC: the kernel requirement (vintf) is CONFIG_SYSVIPC=n"
fi
if grep -Eq '^CONFIG_[A-Z0-9_]+=m$' "$fragment"; then
    die "container.config builds an option as a module, which the vendor_dlkm lists would never load"
fi
python3 "$root/tools/kernel_config.py" check --fragment "$fragment" >/dev/null \
    || die "tools/kernel_config.py check refused the committed fragment"

# The checker bites: a forbidden option (System V IPC), a missing option, a
# module, a line that is not a setting.
mkdir -p "$work/fragments"
cat "$fragment" > "$work/fragments/sysvipc.config"
printf 'CONFIG_SYSVIPC=y\n' >> "$work/fragments/sysvipc.config"
printf 'CONFIG_PID_NS=m\n' > "$work/fragments/module.config"
printf 'CONFIG_USER_NS=y=y\n' > "$work/fragments/twice.config"
if python3 "$root/tools/kernel_config.py" check --fragment "$work/fragments/sysvipc.config" >/dev/null 2>&1; then
    die "the checker accepted a fragment with CONFIG_SYSVIPC"
fi
if python3 "$root/tools/kernel_config.py" check --fragment "$work/fragments/module.config" >/dev/null 2>&1; then
    die "the checker accepted a fragment that builds an option as a module"
fi
if python3 "$root/tools/kernel_config.py" check --fragment "$work/fragments/twice.config" >/dev/null 2>&1; then
    die "the checker accepted a line that is not a single CONFIG_...=value"
fi

# The name, not a path: TARGET_KERNEL_CONFIG resolves it under the kernel configs
# directory, where the helper installs the fragment. A path (_EXT) would bypass it.
has "$root/modules/linux/overlay/BoardConfigExtra.mk" \
    'TARGET_KERNEL_CONFIG += container.config' 'BoardConfigExtra.mk'
lacks "$root/modules/linux/overlay/BoardConfigExtra.mk" 'TARGET_KERNEL_CONFIG_EXT' \
    'BoardConfigExtra.mk (a path skips the install into the kernel tree)'

# The install helper writes the fragment where the appended name resolves, for a
# relative and for an absolute kernel source, and refuses a tree without the
# kernel configs directory.
mkdir -p "$work/tree/kernel/arch/arm64/configs"
python3 "$root/tools/kernel_config.py" install "$work/tree" kernel arm64 >/dev/null
cmp "$fragment" "$work/tree/kernel/arch/arm64/configs/container.config"
# The kernel source of a ROM build is a project synced into the tree, never a
# path outside it: an absolute or escaping source is refused.
mkdir -p "$work/abs/arch/arm64/configs"
if python3 "$root/tools/kernel_config.py" install "$work/tree" "$work/abs" arm64 >/dev/null 2>&1; then
    die "install accepted an absolute kernel source"
fi
mkdir -p "$work/empty/kernel"
if python3 "$root/tools/kernel_config.py" install "$work/empty" kernel arm64 >/dev/null 2>&1; then
    die "install accepted a kernel source without arch/arm64/configs"
fi
if python3 "$root/tools/kernel_config.py" install "$work/tree" "" arm64 >/dev/null 2>&1; then
    die "install accepted an empty kernel source"
fi
if python3 "$root/tools/kernel_config.py" install "$work/tree" kernel ../x >/dev/null 2>&1; then
    die "install accepted an architecture that escapes the kernel source"
fi

# With the synced sources, replay the merge the build runs: the device's
# TARGET_KERNEL_CONFIG name list, resolved under arch/<arch>/configs, then the
# installed container.config last, each through merge_config.sh and olddefconfig,
# all out of tree (O=) so the synced sources keep no generated file.
linux_android_home=${LINUX_ANDROID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android}
tree=$linux_android_home/tree
shopt -s nullglob
merge_scripts=("$tree"/kernel/*/*/scripts/kconfig/merge_config.sh)
boards=("$tree"/device/*/*/BoardConfig*.mk)
shopt -u nullglob
if [ "${#merge_scripts[@]}" -eq 0 ]; then
    echo "kernel sources absent: the merge of the fragment was not replayed"
else
    [ "${#merge_scripts[@]}" -eq 1 ] \
        || die "several kernel sources under $tree/kernel: cannot pick one"
    kernel=${merge_scripts[0]%/scripts/kconfig/merge_config.sh}
    device_boards=()
    for file in "${boards[@]}"; do
        grep -Fq 'TARGET_KERNEL_CONFIG :=' "$file" && device_boards+=("$file")
    done
    [ "${#device_boards[@]}" -eq 1 ] \
        || die "expected one device BoardConfig setting TARGET_KERNEL_CONFIG under $tree/device, found ${#device_boards[@]}"
    readarray -t kernel_configs < <(python3 - "${device_boards[0]}" <<'PY'
import re
import sys

inside = False
buffer = ""
names = []
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle.read().splitlines():
        if not inside:
            match = re.match(r"TARGET_KERNEL_CONFIG\s*:?=\s*(.*)$", line)
            if match is None:
                continue
            inside = True
            buffer = match.group(1)
        else:
            buffer += " " + line
        if not buffer.rstrip().endswith("\\"):
            names = buffer.replace("\\", " ").split()
            break
if not names:
    raise SystemExit("%s: no TARGET_KERNEL_CONFIG" % sys.argv[1])
print("\n".join(names))
PY
)
    [ "${#kernel_configs[@]}" -gt 0 ] \
        || die "cannot parse TARGET_KERNEL_CONFIG from BOARD0"
    configs_dir=
    configs_dirs=0
    for dir in "$kernel"/arch/*/configs; do
        complete=1
        for name in "${kernel_configs[@]}"; do
            [ -f "$dir/$name" ] || { complete=0; break; }
        done
        [ "$complete" = 1 ] || continue
        configs_dir=$dir
        configs_dirs=$((configs_dirs + 1))
    done
    [ "$configs_dirs" -eq 1 ] \
        || die "expected one arch/*/configs holding every name of TARGET_KERNEL_CONFIG, found $configs_dirs"
    arch=${configs_dir#"$kernel/arch/"}
    arch=${arch%%/*}

    # replay <out dir> <yes|no>: the build's configuration merge, out of tree.
    replay() { # <out> <yes|no>
        local out=$1 with=$2 name
        local base=$work/names/kernel/arch/$arch/configs
        mkdir -p "$base" "$out"
        for name in "${kernel_configs[@]}"; do
            [ -f "$configs_dir/$name" ] \
                || die "TARGET_KERNEL_CONFIG names a missing kernel config: $name"
            mkdir -p "$(dirname "$base/$name")"
            cp "$configs_dir/$name" "$base/$name"
        done
        [ "$with" = yes ] && python3 "$root/tools/kernel_config.py" install "$work/names" kernel "$arch" >/dev/null
        cp "$base/${kernel_configs[0]}" "$out/.config"
        make -s -C "$kernel" O="$out" ARCH="$arch" olddefconfig >/dev/null 2>&1 \
            || die "olddefconfig failed on ${kernel_configs[0]}"
        for name in "${kernel_configs[@]:1}"; do
            ( cd "$kernel" && ./scripts/kconfig/merge_config.sh -m -O "$out" "$out/.config" "$base/$name" >/dev/null ) \
                || die "merge_config.sh refused $name"
            make -s -C "$kernel" O="$out" ARCH="$arch" olddefconfig >/dev/null 2>&1 \
                || die "olddefconfig failed after $name"
        done
        if [ "$with" = yes ]; then
            ( cd "$kernel" && ./scripts/kconfig/merge_config.sh -m -O "$out" "$out/.config" "$base/container.config" >/dev/null ) \
                || die "merge_config.sh refused container.config"
            make -s -C "$kernel" O="$out" ARCH="$arch" olddefconfig >/dev/null 2>&1 \
                || die "olddefconfig failed after container.config"
        fi
    }

    replay "$work/with" yes
    replay "$work/without" no
    for want in CONFIG_USER_NS=y CONFIG_PID_NS=y CONFIG_POSIX_MQUEUE=y CONFIG_IPC_NS=y \
            CONFIG_CGROUP_PIDS=y CONFIG_SECURITY_LANDLOCK=y CONFIG_SECURITY_PATH=y; do
        has "$work/with/.config" "$want" "the merged kernel configuration"
    done
    # The kernel requirement: System V IPC out (value n in every framework
    # compatibility matrix), IPC namespaces in through the message queues.
    has "$work/with/.config" '# CONFIG_SYSVIPC is not set' "the merged kernel configuration"
    lacks "$work/with/.config" 'CONFIG_SYSVIPC=y' "the merged kernel configuration"
    python3 - "$work/with/.config" <<'PY'
import sys

lsm = [line for line in open(sys.argv[1], encoding="utf-8") if line.startswith("CONFIG_LSM=")]
if not lsm or '"landlock' not in lsm[0]:
    raise SystemExit("the merged configuration does not enable Landlock in CONFIG_LSM: %r" % lsm)
PY
    # Without the fragment the options are off: the fragment is what turns them on.
    for off in CONFIG_USER_NS CONFIG_PID_NS CONFIG_POSIX_MQUEUE CONFIG_CGROUP_PIDS \
            CONFIG_SECURITY_LANDLOCK; do
        if grep -q "^$off=y$" "$work/without/.config"; then
            die "$off is already on without the fragment: the replay does not prove the fragment"
        fi
    done

    # The vendor module check: no option of the merged configuration became a
    # module, and none left the module list, because the vendor_dlkm lists are
    # fixed and a missing module is silently never loaded.
    grep '=m$' "$work/without/.config" | sort > "$work/modules.without"
    grep '=m$' "$work/with/.config" | sort > "$work/modules.with"
    if ! cmp -s "$work/modules.without" "$work/modules.with"; then
        die "the fragment changed the module list: $(diff "$work/modules.without" "$work/modules.with" | head -5)"
    fi
    printf 'merged kernel configuration: %s\n' \
        "$(grep -E '^CONFIG_(USER_NS|PID_NS|POSIX_MQUEUE|IPC_NS|CGROUP_PIDS|SECURITY_LANDLOCK)=' "$work/with/.config" | tr '\n' ' ')"
    printf 'vendor modules: %s, unchanged\n' "$(wc -l < "$work/modules.with")"
fi

echo "kernel tests passed"
