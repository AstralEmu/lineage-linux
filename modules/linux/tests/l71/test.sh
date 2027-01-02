#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L71: every priv-app the module ships carries a privapp-permissions allowlist that names exactly the
# privileged permissions its manifest requests. Proven on the console 156ea02 (ROM with L59): PcWayland
# requests android.permission.CHANGE_OVERLAY_PACKAGES (signature|privileged) with no allowlist entry,
# and PermissionService.onSystemReady throws IllegalStateException in system_server: a boot loop.
#
# The rule is read from the sources, never from a list of names: for each PcTerminal and PcWayland
# pin (contract/interfaces.json) with the module patch set applied, every android_app with
# privileged: true has its manifest read; a permission whose protectionLevel in the pinned
# frameworks/base core/res/AndroidManifest.xml includes privileged must be in the
# <privapp-permissions package=...> file that Android.bp installs for the app (system_ext
# permissions dir, listed in the app's required), and the file names nothing more.
# Nothing here starts a compositor, a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l71-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

cache=${L71_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l71}

# pin <name> <dest> [filter]: a checkout of the contract pin, fetched once into the cache.
pin() {
    local name=$1 dest=$2 url commit
    read -r url commit < <(python3 -I - "${root}/contract/interfaces.json" "${name}" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"][sys.argv[2]]
print(source["url"], source["commit"])
PY
    )
    grep -Eq '^[0-9a-f]{40}$' <<< "${commit}" || die "the ${name} pin is not a commit"
    if [ ! -d "${dest}/.git" ]; then
        mkdir -p "${dest}"
        git -C "${dest}" init -q
        git -C "${dest}" fetch -q --depth 1 --filter=blob:none "${url}" "${commit}"
        if [ "${name}" = frameworks ]; then
            git -C "${dest}" update-ref HEAD FETCH_HEAD
        else
            git -C "${dest}" checkout -q FETCH_HEAD
        fi
    fi
    [ "$(git -C "${dest}" rev-parse HEAD)" = "${commit}" ] || die "${dest} is not at the pin ${commit}"
}

for app in PcTerminal PcWayland frameworks; do
    pin "${app}" "${cache}/${app}"
done
# frameworks/base is large: only the manifest that defines the protection levels is read from it.
git -C "${cache}/frameworks" show HEAD:core/res/AndroidManifest.xml > "${work}/framework-manifest.xml"

for app in PcTerminal PcWayland; do
    rm -rf "${work:?}/${app}"
    cp -a "${cache}/${app}" "${work}/${app}"
    for p in "${root}/modules/linux/patches/${app}"/*.patch; do
        git -C "${work}/${app}" apply "${p}" || die "the patch ${p##*/} no longer applies to its pin"
    done
done

python3 -I "${here}/rules.py" "${work}/framework-manifest.xml" "${work}/PcTerminal" "${work}/PcWayland" \
    || die "a priv-app requests a privileged permission its allowlist does not name"

# Each check must bite: one change on a copy of the patched pin turns it red.
probe() { # <label> <app> <command run inside the copy> ...
    local label=$1 app=$2 copy="${work}/probe"
    shift 2
    rm -rf "${copy}"
    cp -a "${work}/${app}" "${copy}"
    (cd "${copy}" && "$@")
    if python3 -I "${here}/rules.py" "${work}/framework-manifest.xml" "${copy}" 2>/dev/null; then
        die "red probe ${label}: the check stayed green"
    fi
    printf 'red probe %s: red\n' "${label}"
}
allow=etc/privapp-permissions-pcwayland.xml
probe entry-gone PcWayland sed -i '/SUBSTITUTE_NOTIFICATION_APP_NAME/d' "${allow}"
probe entry-extra PcWayland sed -i 's|</privapp-permissions>|<permission name="android.permission.REBOOT" /></privapp-permissions>|' "${allow}"
probe package-wrong PcWayland sed -i 's|package="org.lineageos.pcwayland"|package="org.example"|' "${allow}"
probe not-installed PcWayland sed -i '/required: \["privapp-permissions-pcwayland.xml"\],/d' Android.bp
icons_allow=etc/privapp-permissions-pcwaylandicons.xml
probe icons-entry-gone PcWayland sed -i '/CHANGE_OVERLAY_PACKAGES/d' "${icons_allow}"
probe icons-entry-extra PcWayland sed -i 's|</privapp-permissions>|<permission name="android.permission.REBOOT" /></privapp-permissions>|' "${icons_allow}"
probe icons-package-wrong PcWayland sed -i 's|package="org.lineageos.pcwaylandicons"|package="org.example"|' "${icons_allow}"
probe icons-not-installed PcWayland sed -i '/required: \["privapp-permissions-pcwaylandicons.xml"\],/d' Android.bp
probe wrong-partition PcWayland sed -i '/^prebuilt_etc/,/^}/ s/    system_ext_specific: true,//' Android.bp
printf 'l71 passed\n'
