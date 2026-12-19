#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Steam launcher of the Astraloid apk repository: starts Valve's Steam client
# through FEX with the arm64 Steam Linux Runtime as compatibility tool.
# The client and the FEX rootfs are downloaded from Valve at package install
# time (not redistributed); starting Steam shows the Steam Subscriber Agreement.
# Repository: https://astralemu.github.io/lineage-linux/apk/aarch64/
set -eu
fex=/usr/share/steam/compatibilitytools.d/fex-emu
runtime=/usr/share/steam/compatibilitytools.d/SteamLinuxRuntime_4-arm64
valve=/usr/lib/steam/valve
rootfs=/usr/lib/steam/fex-rootfs

if [ ! -x "$fex/usr/bin/FEXBash" ]; then
	echo "steam: fex-emu is missing; install it with: apk add fex-emu" >&2
	exit 1
fi
if [ ! -f "$runtime/run" ]; then
	echo "steam: steam-runtime-arm64 is missing; install it with: apk add steam-runtime-arm64" >&2
	exit 1
fi
if [ ! -f "$valve/bin_steam.sh" ] || [ ! -x "$rootfs/bin/sh" ]; then
	echo "steam: the Valve client or the FEX rootfs was not downloaded at install time;" >&2
	echo "steam: reinstall the package with network access: apk fix steam" >&2
	exit 1
fi

export FEX_ROOTFS="$rootfs"
export FEX_THUNKHOSTLIBS="$fex/usr/lib/aarch64-linux-gnu/fex-emu/HostThunks"
export FEX_THUNKGUESTLIBS="$fex/usr/share/fex-emu/GuestThunks"
export STEAMOS=1
export STEAM_RUNTIME=1
exec "$fex/usr/bin/FEXBash" -c 'exec /bin/bash /usr/lib/steam/valve/bin_steam.sh "$@"' steam "$@"
