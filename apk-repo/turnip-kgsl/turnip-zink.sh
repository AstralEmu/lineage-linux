# SPDX-License-Identifier: Apache-2.0
# shellcheck shell=sh
# OpenGL through Zink over the Turnip Vulkan driver (L55). The host exposes the
# Adreno as /dev/kgsl-3d0; without it nothing is changed and the distribution
# OpenGL driver stays selected. A value set by the user is kept.
if [ -c /dev/kgsl-3d0 ] && [ -z "${MESA_LOADER_DRIVER_OVERRIDE:-}" ]; then
	export MESA_LOADER_DRIVER_OVERRIDE=zink
fi
