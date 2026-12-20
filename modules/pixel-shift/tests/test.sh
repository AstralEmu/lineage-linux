#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The walk, the schedule and the service on the host JVM (platform API stubbed
# under tests/stubs), then the packaging contract of the module.
set -euo pipefail
module=$(cd "$(dirname "$0")/.." && pwd)
TMPDIR=${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/tmp}
mkdir -p "$TMPDIR"
export TMPDIR
work=$(mktemp -d "$TMPDIR/pixel-shift-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

die() { echo "FAIL: $*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }

command -v javac >/dev/null || die "a JDK (javac) is required for the pixel shift tests"
readarray -t sources < <(find "$module/overlay/src" "$module/tests" -name '*.java')
javac -Xlint:all -Werror -d "$work" "${sources[@]}"
for name in PathTest ScheduleTest ServiceTest; do
    java -cp "$work" "org.lineageos.server.pixelshift.$name"
done

d=$module/overlay
has "$d/product.mk" 'PRODUCT_SYSTEM_SERVER_JARS_EXTRA += system_ext:pixelshift-service' 'system_server classpath'
has "$d/product.mk" 'PixelShiftOverlay' 'product packages'
has "$d/Android.bp" 'installable: true' 'Android.bp'
has "$d/AndroidManifest.xml" 'android:isStatic="true"' 'overlay manifest'
class=$(sed -n 's:.*<item>\(.*\)</item>.*:\1:p' "$d/res/values/config.xml")
[ -f "$d/src/${class//.//}.java" ] || die "the registered class '$class' has no source"

echo "pixel shift tests passed"
