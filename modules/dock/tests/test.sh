#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The profile logic and the tile service on the host JVM (platform API stubbed
# under tests/stubs), then the packaging contract of the module.
set -euo pipefail
module=$(cd "$(dirname "$0")/.." && pwd)
TMPDIR=${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/tmp}
mkdir -p "$TMPDIR"
export TMPDIR
work=$(mktemp -d "$TMPDIR/dock-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

die() { echo "FAIL: $*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }

command -v javac >/dev/null || die "a JDK (javac) is required for the dock tests"
readarray -t sources < <(find "$module/overlay/tile/src" "$module/tests" -name '*.java')
javac -Xlint:all -Werror -d "$work" "${sources[@]}"
for name in DockProfilesTest DockTileServiceTest; do
    java -cp "$work" "org.lineageos.dock.$name"
done

# The tile app is platform-signed (its signature permissions) and carries the
# Quick Settings service contract of its manifest.
bp=$module/overlay/tile/Android.bp
has "$bp" 'name: "DockTile"' 'Soong modules'
has "$bp" 'certificate: "platform"' 'Soong modules'
manifest=$module/overlay/tile/AndroidManifest.xml
has "$manifest" 'package="org.lineageos.dock"' 'tile manifest'
has "$manifest" 'android.permission.WRITE_SECURE_SETTINGS' 'tile manifest'
has "$manifest" 'android.permission.BIND_QUICK_SETTINGS_TILE' 'tile manifest'
has "$manifest" 'android:exported="true"' 'tile manifest'
has "$manifest" 'android.service.quicksettings.action.QS_TILE' 'tile manifest'
lacks "$manifest" 'android.intent.category.LAUNCHER' 'tile manifest (no launcher icon)'

# The static overlay that makes the device eligible: the two support bools of
# frameworks/base/core/res/res/values/config.xml, no array replacement and no
# internal-display desktop.
d=$module/overlay/desktop
has "$d/AndroidManifest.xml" 'android:isStatic="true"' 'overlay manifest'
has "$d/AndroidManifest.xml" 'android:targetPackage="android"' 'overlay manifest'
config=$d/res/values/config.xml
has "$config" '<bool name="config_isDesktopModeSupported">true</bool>' 'overlay values'
has "$config" '<bool name="config_isDesktopModeDevOptionSupported">true</bool>' 'overlay values'
lacks "$config" '<bool name="config_canInternalDisplayHostDesktops"' 'overlay values (internal display untouched)'
lacks "$config" '<string-array' 'overlay values (no array replaced)'

# The product wiring installs both modules.
has "$module/overlay/product.mk" 'PRODUCT_PACKAGES +=' 'product fragment'
has "$module/overlay/product.mk" 'DockTile' 'product fragment'
has "$module/overlay/product.mk" 'DockDesktopOverlay' 'product fragment'

# The tile app and the README agree on the setting the profiles ride on.
readme=$module/README.md
has "$readme" 'override_desktop_mode_features' 'README'
src=$module/overlay/tile/src/org/lineageos/dock/DockProfiles.java
has "$src" 'SETTING = "override_desktop_mode_features"' 'profile setting'
has "$readme" "$(sed -n 's:.*SETTING = "\(.*\)";.:\1:p' "$src")" 'README names the code key'

echo "dock tests passed"
