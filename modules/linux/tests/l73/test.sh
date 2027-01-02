#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L73: Linux apps take Android's look. PcWayland sends Android's role colors (system_<role>_<light|dark>,
# read by name, never a literal) in portal.settings; pc-portal turns them into the GTK 3, GTK 4/libadwaita
# and KDE/Qt (kdeglobals + color scheme) files of the container user, live and for any palette.
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module patch set in file-name order,
# compiles pc-portal's theme.cc with theme_test.cc (-Wall -Wextra -Werror) and runs it, then checks the
# Android side (Kotlin cannot be compiled on a host: its sources are checked by reading them) and the
# bridge documentation. Nothing here starts a compositor, a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l73-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r pw_url pw_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${pw_pin}" || die "the PcWayland pin is not a commit"

cache=${L73_CACHE:-$HOME/.cache}/lineage-linux/l73
pin=${cache}/PcWayland
if [ ! -d "${pin}/.git" ]; then
    mkdir -p "${pin}"
    git -C "${pin}" init -q
    git -C "${pin}" fetch -q --depth 1 "${pw_url}" "${pw_pin}"
    git -C "${pin}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${pin}" rev-parse HEAD)" = "${pw_pin}" ] || die "${pin} is not at the pin ${pw_pin}: remove it"
[ -z "$(git -C "${pin}" status --porcelain)" ] || die "${pin}: the pin checkout is modified"

setdir=${root}/modules/linux/patches/PcWayland
tree=${work}/tree
cp -a "${pin}" "${tree}"
for patch in "${setdir}"/*.patch; do
    git -C "${tree}" apply "${patch}" || die "${patch##*/} does not apply at the pin with the patches before it"
done

portal=${tree}/x11/pc-portal
[ -f "${portal}/theme.cc" ] && [ -f "${portal}/theme.h" ] || die "the patch set adds no pc-portal theme.cc/theme.h"
"${CXX:-g++}" -std=c++20 -O1 -Wall -Wextra -Werror -I"${portal}" -o "${work}/theme_test" \
    "${here}/theme_test.cc" "${portal}/theme.cc" || die "theme.cc does not compile with its test"
"${work}/theme_test" || die "theme_test failed"

# pc-portal itself still builds where libsystemd is present (the bundle builds it in its Fedora container).
if pkg-config --exists libsystemd 2>/dev/null; then
    make -C "${portal}" OUT="${work}/portal-build" CXX="${CXX:-g++}" >/dev/null || die "pc-portal does not build"
fi

# The Android side: roles read by name from the framework, one palette field, no color literal.
core=${tree}/core/src/org/lineageos/pcwayland/core/Portal.kt
glue=${tree}/src/org/lineageos/pcwayland/LinuxPortal.kt
grep -Fq 'getIdentifier' "${glue}" || die "the roles are not read by name from the system resources"
grep -Fq '"palette"' "${core}" || die "portal.settings carries no palette field"
grep -Fq 'system_' "${core}" || die "the system_<role> names are missing"
if grep -Eq '"#[0-9a-fA-F]{6}"|0x[fF]{2}[0-9a-fA-F]{6}' "${core}"; then
    die "a color literal is written in the palette code"
fi
grep -Fq 'palette' "${tree}/BRIDGE.md" || die "BRIDGE.md does not document the palette field"
grep -Fq 'applyTheme' "${portal}/settings.cc" || die "pc-portal's settings handler never applies the theme"

# ---- the Qt/KDE half: pc-containerd gives Qt the "kde" platform theme and the image packages load it -------
read -r pt_url pt_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcTerminal"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${pt_pin}" || die "the PcTerminal pin is not a commit"
tpin=${cache}/PcTerminal
if [ ! -d "${tpin}/.git" ]; then
    mkdir -p "${tpin}"
    git -C "${tpin}" init -q
    git -C "${tpin}" fetch -q --depth 1 "${pt_url}" "${pt_pin}"
    git -C "${tpin}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${tpin}" rev-parse HEAD)" = "${pt_pin}" ] || die "${tpin} is not at the pin ${pt_pin}: remove it"
[ -z "$(git -C "${tpin}" status --porcelain)" ] || die "${tpin}: the pin checkout is modified"
ttree=${work}/pcterminal
cp -a "${tpin}" "${ttree}"
for patch in "${root}"/modules/linux/patches/PcTerminal/*.patch; do
    git -C "${ttree}" apply "${patch}" || die "${patch##*/} does not apply at the PcTerminal pin with the patches before it"
done
cd_src=${ttree}/containerd
# -U_FORTIFY_SOURCE: a distro gcc adds it to optimised builds and glibc then flags best-effort calls of the pin
# (fchmodat, read, realpath) with -Werror, with and without our patches (same as l67); every -Wall -Wextra
# warning stays an error. The test binary never ships: the device builds the daemon with Soong.
mapfile -t cd_srcs < <(find "${cd_src}/src" -name '*.c' ! -name main.c | sort)
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wextra -Werror -U_FORTIFY_SOURCE -I"${cd_src}/src" -I"${cd_src}/tests" -o "${work}/qt_theme_test" \
    "${here}/qt_theme_test.c" "${cd_srcs[@]}" -lzstd \
    || die "pc-containerd does not compile with the Qt theme test"
"${work}/qt_theme_test" || die "qt_theme_test failed: Qt does not get the kde platform theme with plasma-integration"
grep -Fq 'plasma-integration' "${root}/image/build-image.sh" || die "the image does not install plasma-integration"
printf 'l73: ok\n'
