#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L13: the SELinux grants the compositor's serving socket and the catalog's icon
# reads need, on top of the pc-containerd policy that ships with the pins
# (PcTerminal/containerd/sepolicy/private/pc_containerd.te grants the dir and the
# fifos only). Without the file grant the compositor fails on its lock file and
# never binds wayland-0 ("compositor: bind ... Permission denied", ROM f834c35,
# console 156ea02); without the pc_linux_data_file grant the app's icons fall
# back to letter tiles ("denied { read } ... foot.svg ... tclass=file").
# Run from the repository root, or from CI (.github/workflows/ci.yml).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
te=$root/modules/linux/overlay/sepolicy/pc_wayland.te
test() { printf '%s\n' "$*" >&2; exit 1; }

# The file exists and describes exactly the two subjects the launch chain needs.
[ -f "$te" ] || test "the module carries no pc_wayland.te: the compositor cannot serve"
grep -qF -- 'allow system_app pc_wayland_data_file:file { create open read write getattr setattr lock unlink };' "$te" \
    || test 'pc_wayland.te lacks the system_app file grant (the lock file)'
grep -qF -- 'allow system_app pc_wayland_data_file:sock_file { create open read write getattr setattr unlink };' "$te" \
    || test 'pc_wayland.te lacks the system_app sock_file grant (the wayland-0 socket)'
grep -qF -- 'allow system_app pc_linux_data_file:file { getattr open read };' "$te" \
    || test 'pc_wayland.te lacks the catalog icon read (pc_linux_data_file:file)'

# Nothing broader: no rule grants a whole class-set attribute or another domain.
grep -Eq 'allow (domain|appdomain|platform_app|priv_app) ' "$te" \
    && test 'pc_wayland.te grants a broad domain: narrow it to system_app'
grep -Eq 'pc_wayland_data_file:(file|sock_file) \*' "$te" \
    || true
! grep -Eq 'allow system_app pc_[a-z_]+:(file|sock_file|dir) \*' "$te" \
    || test 'pc_wayland.te grants a whole class: name every operation instead'
printf 'l13 policy test passed\n'
