#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L55: the container gets the Adreno GPU.
#
# The deliveries ride the pinned sources, the platform policy and the build
# inputs, and each is checked on a checkout of the pin it was written against:
#   - the KGSL node: pc-containerd bind-mounts /dev/kgsl-3d0 next to /dev/dri,
#     /dev/snd and /dev/fuse (a PcTerminal patch), proven by the mount-plan C
#     suite on the patched pin, and the platform policy grants the domain the
#     device node the containers' programs open, map and ioctl with the
#     Vulkan driver;
#   - every program of a container gets OpenGL through Zink (MESA_LOADER_DRIVER_OVERRIDE) when the host
#     shares the GPU and the container holds the Turnip ICD file, and a container made before the
#     apk repository was published enables it and installs the driver at its next start (S9, S10);
#   - the test_gpu build keeps -Werror except for unused-result: inroot.c is the pin, and the runner
#     glibc flags its fchmodat call (CI run 53319875957), which is not this delivery;
#   - the packages: the pmOS container profile installs the Vulkan loader and
#     tools and the turnip-kgsl driver (optional line: a name the
#     repositories do not carry is skipped per package, basepkgs.c), proven by
#     the base-packages C suite; the apk repository builds the driver with
#     -Dfreedreno-kmds=kgsl, the flag the distribution Mesa of Alpine v3.25
#     does not carry (mesa-vulkan-freedreno 26.3.2 builds
#     -Dfreedreno-kmds=msm,virtio and its libvulkan_freedreno.so holds no
#     /dev/kgsl-3d0, read from the package on 2026-12-27), with the ICD file
#     the device run proved; apkrepo.py rolls the newest Mesa release the
#     archive.mesa3d.org index publishes into the recipe at build time; the
#     image build installs vulkan-loader and vulkan-tools and, when the extra
#     apk repository is enabled, the driver.
#
# The driver is Mesa main resolved at build time (git server, no release pin)
# with the reviewed files of the public Banners-Turnip repository (SHA-256
# allow list); S5 and S6 hold the anchors of that recipe and resolver.
#
# Fetches the pinned PcTerminal and the pinned platform policy
# (contract/interfaces.json), applies the module patch set and the platform
# patch set in file-name order and checks the anchors above; every anchor is
# proven to bite by mutating one line of a staged copy. Nothing here starts a
# container or a device, and no ROM is dispatched.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l55-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }

python3 -I - "$root/contract/interfaces.json" <<'PY' > "$work/pin.env"
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
read -r terminal_url terminal_pin < "$work/pin.env"
grep -Eq "^[0-9a-f]{40}$" <<< "$terminal_pin" || die "the contract pin is not a commit"

# gcc or cc: the mount-plan and base-package C suites run on the host.
cc_bin=$(command -v cc || command -v gcc) || die "no cc or gcc on the host"

cache=${L55_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l55}
checkout=${cache}/PcTerminal
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "$terminal_url" "$terminal_pin"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "$terminal_pin" ] || die "${checkout} is not at the pin ${terminal_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] || die "${checkout}: the pin checkout is modified"
sepolicy_checkout=${cache}/sepolicy
sepolicy_pin=50f04a0f2c10954c74fb4df1947db338332430d8
if [ ! -d "${sepolicy_checkout}/.git" ]; then
    mkdir -p "${sepolicy_checkout}"
    git -C "${sepolicy_checkout}" init -q
    git -C "${sepolicy_checkout}" fetch -q --depth 1 \
        https://github.com/LineageOS/android_system_sepolicy "$sepolicy_pin"
    git -C "${sepolicy_checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${sepolicy_checkout}" rev-parse HEAD)" = "$sepolicy_pin" ] \
    || die "${sepolicy_checkout} is not at the pin ${sepolicy_pin}"
[ -z "$(git -C "${sepolicy_checkout}" status --porcelain)" ] || die "${sepolicy_checkout}: the pin checkout is modified"

prepare() { # <destination> <checkout> <patch directory>: the pin with a patch set applied
    local dest=$1 checkout=$2 glob=$3 patch
    rm -rf "$dest"
    cp -a "$checkout" "$dest"
    for patch in "$glob"/*.patch; do
        git -C "$dest" apply "$patch" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}

stage() { # copies of the build inputs: every check and mutation reads a staged
    # copy, so no red run touches the repository itself
    local dir=$1
    mkdir -p "$dir/apk-repo/turnip-kgsl" "$dir/image"
    cp "$root/apk-repo/build.sh" "$dir/apk-repo/build.sh" 2>/dev/null || :
    cp "$root/apk-repo/apkrepo.py" "$dir/apk-repo/apkrepo.py" 2>/dev/null || :
    cp "$root/apk-repo/turnip-kgsl/APKBUILD" "$dir/apk-repo/turnip-kgsl/APKBUILD" 2>/dev/null || :
    cp "$root/apk-repo/turnip-kgsl/banners-patches.list" "$dir/apk-repo/turnip-kgsl/banners-patches.list" 2>/dev/null || :
    cp "$root/apk-repo/turnip-kgsl/turnip-zink.sh" "$dir/apk-repo/turnip-kgsl/turnip-zink.sh" 2>/dev/null || :
    cp "$root/apk-repo/turnip-kgsl/kgsl-pwr-max.patch" "$dir/apk-repo/turnip-kgsl/kgsl-pwr-max.patch" 2>/dev/null || :
    cp "$root/image/build-image.sh" "$dir/image/build-image.sh" 2>/dev/null || :
    cp "$root/tests/test_apk_repo.py" "$dir/test_apk_repo.py" 2>/dev/null || :
}

gpu_tuning_ok() { # <staged turnip-kgsl recipe directory>: S11
    local recipe=$1 patch helper sums
    patch=$recipe/kgsl-pwr-max.patch
    [ -f "$patch" ] || return 1
    # the recipe applies it and pins its hash
    grep -Fq 'kgsl-pwr-max.patch' "$recipe/APKBUILD" || return 1
    sums=$(sha512sum "$patch" | cut -d' ' -f1)
    grep -Fq "$sums  kgsl-pwr-max.patch" "$recipe/APKBUILD" || return 1
    # opt-in and gated: the constraint is requested only for a GPU id that the
    # environment names, through the kernel's own constraint structure
    grep -Fq '+   if (tu_kgsl_gpu_id_listed(debug_get_option("TU_KGSL_PWR_MAX", NULL),' "$patch" || return 1
    grep -Fq 'fd_dev_gpu_id(&dev->physical_device->dev_id)' "$patch" || return 1
    grep -Fq 'KGSL_PROP_PWR_CONSTRAINT' "$patch" || return 1
    # the barrier fix stays on the reviewed list, with its hash
    grep -Eq '^[0-9a-f]{64}  patches/common/barrier_waves_late\.py$' "$recipe/banners-patches.list" || return 1
    # nothing that forces a value on every device is in the list
    ! grep -Eq '^[0-9a-f]{64}  .*(force_sysmem|mtr_gmem|mtr_pwr)' "$recipe/banners-patches.list" || return 1
    # the gate itself is compiled and run: nominal, edge, error
    helper=$work/gpu-list.c
    {
        printf '%s\n' '#include <errno.h>' '#include <stdbool.h>' '#include <stdint.h>' '#include <stdlib.h>' '#include <stdio.h>'
        sed -n '/l55:gpu-list begin/,/l55:gpu-list end/{ s/^+//; p; }' "$patch"
        cat <<'C'
int main(void)
{
   int bad = 0;
#define T(list, id, want) do { if (tu_kgsl_gpu_id_listed(list, id) != (want)) { printf("gate %s %u\n", list ? list : "NULL", id); bad = 1; } } while (0)
   T("740", 740, true);
   T("630,740,750", 740, true);
   T(" 650 , 740", 740, true);
   T("740,", 740, true);
   T("630,650", 740, false);
   T(NULL, 740, false);
   T("", 740, false);
   T("7400", 740, false);
   T("74", 740, false);
   T("74x", 74, false);
   T("x,740", 740, true);
   T("-740", 740, false);
   T("99999999999999999999", 740, false);
   T("all", 740, false);
   return bad;
}
C
    } > "$helper"
    "$cc_bin" -O1 -g -Wall -Wextra -Werror -std=gnu11 -o "$work/gpu-list" "$helper" && "$work/gpu-list"
}

checks() { # <terminal pinned checkout> <sepolicy pinned checkout> <staged inputs>
    local terminal=$1 sepolicy=$2 staged=$3 failed=0 apk
    apk=$staged/apk-repo
    if grep -Fq '{ "kgsl-3d0", MOUNT_BIND, 1 }' "$terminal/containerd/src/mounts.c" \
        && grep -qF '/* the Adreno device node the Vulkan driver of the container renders through */' \
            "$terminal/containerd/tests/test_mounts.c" \
        && "$cc_bin" -O1 -g -Wall -Wextra -Werror -std=gnu11 \
            -I"$terminal/containerd/src" -o "$work/test_mounts" \
            "$terminal/containerd/tests/test_mounts.c" "$terminal/containerd/src/mounts.c" \
        && "$work/test_mounts"; then
        printf "%s\n" "ok S1 the plan mounts /dev/kgsl-3d0, its C suite is green"
    else
        printf "FAIL S1 the mount plan carries no KGSL host device or its C suite fails\n"
        failed=1
    fi
    if grep -Fq 'vulkan-loader vulkan-tools turnip-kgsl' "$terminal/containerd/src/basepkgs.c" \
        && "$cc_bin" -O1 -g -Wall -Wextra -Werror -std=gnu11 \
            -I"$terminal/containerd/src" -o "$work/test_basepkgs" \
            "$terminal/containerd/tests/test_basepkgs.c" "$terminal/containerd/src/basepkgs.c" \
        && "$work/test_basepkgs"; then
        printf "%s\n" "ok S2 the pmOS container list installs the Vulkan stack, its C suite is green"
    else
        printf "FAIL S2 the pmOS container list installs no Vulkan stack or its C suite fails\n"
        failed=1
    fi
    grep -Fq 'allow pc_containerd gpu_device:chr_file { getattr open read write map ioctl };' \
        "$sepolicy/private/pc_containerd.te" \
        || { printf "FAIL S3 the platform policy grants no GPU device access\n"; failed=1; }
    if grep -qF 'turnip-kgsl pc-auth; do' "$apk/build.sh" \
        && grep -qF 'expected 5 packages' "$apk/build.sh"; then
        printf "%s\n" "ok S4 the apk repository builds the KGSL driver package"
    else
        printf "FAIL S4 the apk repository does not build the driver\n"
        failed=1
    fi
    if grep -Eq -- '-Dfreedreno-kmds=msm,kgsl' "$apk/turnip-kgsl/APKBUILD" \
        && grep -qF 'freedreno_icd.kgsl.json' "$apk/turnip-kgsl/APKBUILD" \
        && grep -qF 'depends="vulkan-loader mesa-dri-gallium"' "$apk/turnip-kgsl/APKBUILD" \
        && grep -qF 'patches/linux/kgsl-drm-node.patch' "$apk/turnip-kgsl/banners-patches.list" \
        && grep -qF 'MESA_LOADER_DRIVER_OVERRIDE=zink' "$apk/turnip-kgsl/turnip-zink.sh" \
        && sh -n "$apk/turnip-kgsl/APKBUILD"; then
        printf "%s\n" "ok S5 the recipe builds Mesa main with the KGSL backend, the reviewed patch list, the proven ICD and the Zink profile"
    else
        printf "FAIL S5 the driver recipe is not the KGSL build\n"
        failed=1
    fi
    if ! { grep -Fq 'def resolve_turnip' "$apk/apkrepo.py" \
        && grep -Fq 'def mesa_snapshot' "$apk/apkrepo.py"; }; then
        printf "FAIL S6 the repository resolver does not roll the driver\n"
        failed=1
    fi
    if grep -Fq 'packages_graphics' "$staged/image/build-image.sh" \
        && grep -Fq 'vulkan-loader,vulkan-tools' "$staged/image/build-image.sh" \
        && grep -Fq 'turnip-kgsl' "$staged/image/build-image.sh"; then
        printf "%s\n" "ok S7 the image build installs the Vulkan stack and the driver"
    else
        printf "FAIL S7 the image build installs no Vulkan stack\n"
        failed=1
    fi
    grep -qF '"fex-emu", "steam-runtime-arm64", "steam", "turnip-kgsl"' "$staged/test_apk_repo.py" \
        || { printf "FAIL S8 the repository tests do not cover the driver recipe\n"; failed=1; }
    if grep -Fq '"zink"' "$terminal/containerd/src/gpu.c" \
        && grep -Fq 'MESA_LOADER_DRIVER_OVERRIDE' "$terminal/containerd/src/runtime.c" \
        && [ "$(grep -c 'find_gpu_driver\|read_gpu_driver' "$terminal/containerd/src/server.c")" -ge 3 ] \
        && "$cc_bin" -O1 -g -Wall -Wextra -Werror -Wno-error=unused-result -std=gnu11 \
            -I"$terminal/containerd/src" -o "$work/test_gpu" \
            "$terminal/containerd/tests/test_gpu.c" "$terminal/containerd/src/gpu.c" \
            "$terminal/containerd/src/inroot.c" \
        && "$work/test_gpu" \
        && "$cc_bin" -O1 -g -Wall -Wextra -Werror -std=gnu11 \
            -I"$terminal/containerd/src" -o "$work/test_runtime" \
            "$terminal/containerd/tests/test_runtime.c" "$terminal/containerd/src/runtime.c" \
        && "$work/test_runtime"; then
        printf "%s\n" "ok S9 every program of a container gets OpenGL through Zink when the host GPU and the Turnip driver are there"
    else
        printf "FAIL S9 the programs of a container do not get Zink, or its C suites fail\n"
        failed=1
    fi
    if grep -Fq '{ "gpu-driver"' "$terminal/containerd/src/session.c" \
        && grep -Fq 'apk add turnip-kgsl' "$terminal/containerd/src/gpudriver.c" \
        && grep -Fq 'installs_the_gpu_driver_only_when_it_is_missing' "$terminal/containerd/tests/test_session.c" \
        && "$cc_bin" -O1 -g -Wall -Wextra -Werror -std=gnu11 \
            -I"$terminal/containerd/src" -o "$work/test_gpudriver" \
            "$terminal/containerd/tests/test_gpudriver.c" "$terminal/containerd/src/gpudriver.c" \
        && "$work/test_gpudriver"; then
        printf "%s\n" "ok S10 a container made before the repository was published enables it and installs the driver at its next start"
    else
        printf "FAIL S10 an already provisioned container gets no driver, or its script suite fails\n"
        failed=1
    fi
    if gpu_tuning_ok "$apk/turnip-kgsl"; then
        printf "%s\n" "ok S11 the performance patches are gated on the GPU id: opt-in power constraint, the ir3 barrier fix neutral, nothing forced on every device"
    else
        printf "FAIL S11 the performance patches are not gated on the GPU id or their gate fails its suite\n"
        failed=1
    fi
    [ "$failed" = 0 ] || return 1
    printf "%s\n" "11 checks, 0 failed"
}

prepare "$work/patched" "$checkout" "$root/modules/linux/patches/PcTerminal"
prepare "$work/sepolicy" "$sepolicy_checkout" "$root/modules/linux/platform-patches"
stage "$work/staged"
out=$(checks "$work/patched" "$work/sepolicy" "$work/staged") \
    || { printf "%s\n" "$out" >&2; die "a check fails on the patched pins"; }
grep -Eq "^11 checks, 0 failed$" <<< "$out" || die "unexpected summary: $out"
printf "%s\n" "$out"
printf "pin: PcTerminal %s, sepolicy %s\n" "$terminal_pin" "$sepolicy_pin"

red() { # <label> <expected id> <file> <sed script>: the mutation must fail one check, alone
    local label=$1 want=$2 file=$3 expression=$4 copy out status=0
    copy="$work/$label"
    case $file in
        containerd/*)
            prepare "$copy" "$checkout" "$root/modules/linux/patches/PcTerminal"
            stage "$work/staged"
            sed -i "$expression" "$copy/$file"
            out=$(checks "$copy" "$work/sepolicy" "$work/staged") 2>/dev/null || status=$?
            ;;
        platform-patches/*)
            prepare "$copy" "$sepolicy_checkout" "$root/modules/linux/platform-patches"
            sed -i "$expression" "$copy/private/pc_containerd.te"
            out=$(checks "$work/patched" "$copy" "$work/staged") 2>/dev/null || status=$?
            ;;
        *)
            stage "$copy"
            sed -i "$expression" "$copy/$file"
            out=$(checks "$work/patched" "$work/sepolicy" "$copy") 2>/dev/null || status=$?
            ;;
    esac
    [ "$status" -ne 0 ] || die "$label: every check still passes with the $want anchor changed"
    grep -q "^FAIL $want " <<< "$out" || die "$label: $want did not go red: $(grep '^FAIL' <<< "$out" | head -n 3)"
    [ "$(grep -c '^FAIL ' <<< "$out")" = 1 ] || die "$label: more than one check went red"
    printf "red %s: %s\n" "$label" "$want"
}
red no-kgsl-mount S1 containerd/src/mounts.c '/kgsl-3d0/d'
red no-vulkan-list S2 containerd/src/basepkgs.c '/vulkan-loader vulkan-tools turnip-kgsl/s/vulkan-loader vulkan-tools//'
red no-driver-name S2 containerd/src/basepkgs.c '/vulkan-loader vulkan-tools turnip-kgsl/s/ turnip-kgsl//'
red no-gpu-policy S3 platform-patches/pc_containerd.te '/allow pc_containerd gpu_device:chr_file { getattr open read write map ioctl };/d'
red no-build-entry S4 apk-repo/build.sh '/turnip-kgsl pc-auth; do/s/ turnip-kgsl//'
red no-apk-driver S5 apk-repo/turnip-kgsl/APKBUILD '/-Dfreedreno-kmds=msm,kgsl/d'
red no-patch-list S5 apk-repo/turnip-kgsl/banners-patches.list '/kgsl-drm-node.patch/d'
red no-zink-profile S5 apk-repo/turnip-kgsl/turnip-zink.sh '/MESA_LOADER_DRIVER_OVERRIDE=zink/d'
red no-gpu-gate S11 apk-repo/turnip-kgsl/kgsl-pwr-max.patch 's/tu_kgsl_gpu_id_listed(debug_get_option/tu_kgsl_gpu_id_listed(debug_get_optionx/'
red gate-accepts-all S11 apk-repo/turnip-kgsl/kgsl-pwr-max.patch 's/if (id == gpu_id \&\& /if (/'
red no-barrier-fix S11 apk-repo/turnip-kgsl/banners-patches.list '/barrier_waves_late/d'
red no-resolver S6 apk-repo/apkrepo.py '/def resolve_turnip/ { s/def resolve_turnip/def resolve_xturnip/; }'
red no-image-vulkan S7 image/build-image.sh '/packages_graphics/d'
red no-recipe-test S8 test_apk_repo.py '/"steam", "turnip-kgsl"/s/, "turnip-kgsl"//'
red no-zink-env S9 containerd/src/runtime.c '/MESA_LOADER_DRIVER_OVERRIDE/s/MESA_LOADER_DRIVER_OVERRIDE/MESA_X/'
red no-zink-gate S9 containerd/src/gpu.c 's/has_gpu_node(dev) && has_gpu_icd(root_fd)/has_gpu_node(dev)/'
red no-gpu-piece S10 containerd/src/session.c '/{ "gpu-driver"/d'
red no-driver-add S10 containerd/src/gpudriver.c 's/apk add turnip-kgsl/apk add turnip-x/'

printf "%s\n" "l55 tests passed"
