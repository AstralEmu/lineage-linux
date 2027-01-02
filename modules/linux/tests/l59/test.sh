#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L59: the launchers list real desktop applications only, one entry per app,
# real name and icon, never a non-app entry.
#
# The publisher decides what the launchers read (any launcher, the framework
# patch of L48): pc-containerd hands over every .desktop entry the Desktop
# Entry spec leaves shown, so pc-containerd's "shown" is not the rule an ANDROID
# launcher needs. The patch set carries the rule: NoDisplay entries stay out (the
# daemon flags them), a settings entry (a preferences editor) carries no app
# category and stays out, of one program only its canonical entry lists (its
# server does not), a Flatpak install keeps its entries, and PcWayland's own app
# list (the desktop mode's app view) reads the same rule, so the two lists can
# never drift. No package name is named anywhere: the vocabulary of Categories
# and the canonical desktop id are the whole rule.
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module
# patch set in file-name order and checks the patched sources:
# modules/linux/tests/l59/rules.py holds the checks; this script proves each one
# bites by taking one anchor off a copied checkout. Nothing here starts a
# compositor, a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l59-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r pc_url pc_pin < <(python3 -I - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${pc_pin}" || die "the PcWayland pin is not a commit"
cache=${L59_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l59}
checkout=${cache}/PcWayland
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "${pc_url}" "${pc_pin}"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "${pc_pin}" ] \
    || die "${checkout} is not at the pin ${pc_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] \
    || die "${checkout}: the pin checkout is modified"

setdir=${root}/modules/linux/patches/PcWayland
set -- "${setdir}"/*.patch
[ -f "$1" ] || die "the PcWayland patch set is empty"
patch=${root}/modules/linux/patches/PcWayland/0010-pcwayland-real-desktop-applications.patch

prepare() { # <dest>: a pristine copy of the pin with the patch set applied
    local dest=$1 patch
    rm -rf "${dest}"
    cp -a "${checkout}" "${dest}"
    for p in "${setdir}"/*.patch; do
        git -C "${dest}" apply "${p}" \
            || die "the patch ${p##*/} no longer applies to its pin"
    done
}

patched=${work}/patched
prepare "${patched}"
out=$(python3 -I "${here}/rules.py" "${patched}") \
    || { printf '%s\n' "${out}" >&2; die "a check fails on the patched pin"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" \
    || die "unexpected summary: $(printf "%s\n" "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'

# The rule must name no app: no package name, no entry name, anywhere in it.
if grep -qiE 'foot|pcmanfm' "${patch}"; then
    die "the rule names an app: it must stay a vocabulary rule"
fi

# The module README carries the rule (doc moves with the code).
grep -q 'real desktop applications' "${root}/modules/linux/README.md" \
    || die "modules/linux/README.md does not carry the real-applications rule"

# Nothing here compiles Kotlin, so at least the patched class must still hold its
# companion: a brace too many closes it early and the ROM build fails hours in.
python3 -I - "${patched}/core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt" <<'PY' \
    || die "ShortcutPlan.kt: the class is closed early or left open"
import re, sys
code = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"', '', open(sys.argv[1], encoding="utf-8").read(), flags=re.S)
depth = 0
for token in re.findall(r"[{}]|\bcompanion object\b", code):
    if token == "companion object":
        sys.exit(0 if depth == 1 and code.count("{") == code.count("}") else 1)
    depth += 1 if token == "{" else -1
sys.exit(1)
PY
printf 'pins: PcWayland %s\n' "${pc_pin}"

# The SVG icons: the same rule and the same brace discipline on the geometry file.
python3 -I - "${patched}/core/src/org/lineageos/pcwayland/core/SvgGeometry.kt" <<'PY' || die "SvgGeometry.kt: the class is closed early or left open"
import re, sys
code = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"', '', open(sys.argv[1], encoding="utf-8").read(), flags=re.S)
depth = 0
for token in re.findall(r"[{}]|\bcompanion object\b", code):
    if token == "companion object":
        sys.exit(0 if depth == 1 and code.count("{") == code.count("}") else 1)
    depth += 1 if token == "{" else -1
sys.exit(1)
PY

# The SVG number grammar on the shipped strings (the console report of Discover).
out=$(python3 -I "${here}/svg_numbers.py" "${patched}") \
    || { printf '%s\n' "${out}" >&2; die "the SVG number grammar fails on the patched pin"; }
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'

# ---- the red runs --------------------------------------------------------------------------
# One anchor per check: the copy is mutated, and the check that guards it must
# go red, alone.
copy_of() { # <destination> <checkout>: a copy, so a mutated file never touches the run copy
    rm -rf "$1"
    cp -a "$2" "$1"
    [ -d "$1/.git" ] || die "cannot copy $2 to $1"
}
red() { # <label> <expected id> <sed expression> <file>
    local label=$1 want=$2 expression=$3 file copy out="" status=0
    shift 3
    copy=${work}/${label}
    copy_of "${copy}" "${patched}"
    for file in "$@"; do
        [ -f "${copy}/${file}" ] || die "${label}: no such file: ${file}"
        sed -i "${expression}" "${copy}/${file}" \
            || die "${label}: cannot mutate ${file}"
    done
    out=$(python3 -I "${here}/rules.py" "${copy}") || status=$?
    [ "${status}" -ne 0 ] \
        || die "${label}: every check still passes without the anchor"
    grep -q "^FAIL ${want}: " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf "%s\n" "${out}" | grep "^FAIL" | head -n 3)"
    [ "$(printf '%s\n' "${out}" | grep -c '^FAIL ')" = 1 ] \
        || die "${label}: more than one check went red: $(printf "%s\n" "${out}" | grep "^FAIL")"
    printf 'red %s: %s\n' "${label}" "${want}"
}

plan=core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt
red publish-gone publish 's/val shortcuts = launcherEntries(entries)/val shortcuts = entries.filter { !it.app.isHidden }/' "${plan}"
red rule-gone rule 's/fun launcherEntries(entries: List<AppShortcut>): List<AppShortcut> {/fun launcherEntriesGone(entries: List<AppShortcut>): List<AppShortcut> {/' "${plan}"
red settings-kept settings 's/it.endsWith("Settings")/it.endsWith("Setting")/' "${plan}"
red canonical-lost canonical 's/, ignoreCase = true)/, ignoreCase = FALSE)/' "${plan}"
red flatpak-folded flatpak 's/partition { it.app.isFlatpak }/partition { it.app.isFlatpak != true }/' "${plan}"
red appcatalog-stale appcatalog 's/ShortcutPlan.launcherEntries(entries())/entries().filter { !it.app.isHidden }/' \
    src/org/lineageos/pcwayland/AppCatalog.kt
red readme-stale readme '/real desktop applications/d' README.md

geo=core/src/org/lineageos/pcwayland/core/SvgGeometry.kt
red svg-numbers-gone svg-numbers 's/private fun numbersOf(text: String): List<Double>/private fun numbersOfGone(text: String): List<Double>/' "${geo}"
red svg-parse-old svg-parse 's/numbersOf(match.groupValues/numbersOfStale(match.groupValues/' "${geo}"
red svg-split-back svg-split-gone 's/^object SvgTransform {/object SvgTransform {\n    val STALE = "split(SEPARATOR).mapNotNull { it.toDoubleOrNull() }"/' "${geo}"

red svg-readme-gone svg-readme '/a sign starts the next number/d' README.md

# The icon slots (L59): each anchor of the slot rule, the overlay and the publication order.
slots=core/src/org/lineageos/pcwayland/core/IconSlots.kt
sync=src/org/lineageos/pcwayland/ShortcutSync.kt
client=src/org/lineageos/pcwayland/IconOverlay.kt
staging=icons/src/org/lineageos/pcwaylandicons/IconStaging.kt
service=icons/src/org/lineageos/pcwaylandicons/IconService.kt
icons_manifest=icons/AndroidManifest.xml
red slot-rule-gone slot-rule 's/fun assign(ids: List<String>, previous/fun assignGone(ids: List<String>, previous/' "${slots}"
red slot-extras-gone slot-extras 's/putInt(IconSlots.EXTRA_ICON_SLOT, slot)/putInt("x", slot)/' "${sync}"
red slot-capacity-gone slot-capacity 's/context.resources.getInteger(R.integer.linux_app_icon_slots)/600/' "${sync}"
red overlay-failed-gone overlay-failed-unpublished 's/if (!iconOverlay.apply(icons)) return/iconOverlay.apply(icons)/' "${sync}"
red overlay-late overlay-first 's/shortcuts.setDynamicShortcuts(infos)/shortcuts.setDynamicShortcutsNow(infos)/' "${sync}"
red overlay-target-gone overlay-own-package 's/FabricatedOverlay(OVERLAY_NAME, IconTransfer.TARGET_PACKAGE)/FabricatedOverlay(OVERLAY_NAME, "x")/' "${staging}"
red overlay-resource-gone overlay-slot-resource 's/IconSlots.resourceName(slot)}"/slotName}"/' "${staging}"
red session-fd-gone overlay-session-fd 's/val reader = session.openRead(name)/val reader = openElsewhere(name)/' "${staging}"
red session-kept overlay-session-abandoned 's/runCatching { installer.abandonSession(id) }/Unit/' "${staging}"
red permission-gone overlay-permission 's/CHANGE_OVERLAY_PACKAGES/CHANGE_OVERLAY_PACKAGE/' "${icons_manifest}"

# The icons package (L59, console 156ea02 ROM 0104): the compositor (system_app) may not read the
# staged file it sent to the overlay service, so a package of its own, in the platform_app domain,
# stages the file and commits the overlay. The probes take each anchor of that split off alone.
red icons-module-gone icons-package 's/name: "PcWaylandIcons",/name: "PcWaylandIconsGone",/' Android.bp
red icons-manifest-gone icons-manifest 's|manifest: "icons/AndroidManifest.xml",|manifest: "AndroidManifest.xml",|' Android.bp
red icons-resources-back icons-no-compositor-resources 's/resource_dirs: \[\],//' Android.bp
red icons-package-renamed icons-package-name 's/package="org.lineageos.pcwaylandicons"/package="org.example"/' "${icons_manifest}"
red icons-permission-normal icons-permission-signature 's/android:protectionLevel="signature"/android:protectionLevel="normal"/' "${icons_manifest}"
red icons-service-open icons-service-guarded 's/android:permission="org.lineageos.pcwaylandicons.permission.FILL"//' "${icons_manifest}"
red icons-unvalidated icons-validates 's/IconTransfer.acceptable(/IconTransfer.accepted(/' "${service}"
red icons-count-ignored icons-count-checked 's/check(descriptors.size == expected)/Unit/' "${staging}"
red transfer-test-gone transfer-unit-test 's/fun anIconBeyondTheBoundIsRefused()/fun gone()/' core/tests/org/lineageos/pcwayland/core/IconTransferTest.kt
red client-unbound client-binds 's/context.bindService(/context.startService(/' "${client}"
red client-permission-gone client-permission 's/org.lineageos.pcwaylandicons.permission.FILL/org.example.FILL/' AndroidManifest.xml
red client-overlay-back client-no-overlay 's/^class IconOverlay/val stale = FabricatedOverlay("x", "y")\nclass IconOverlay/' "${client}"
red client-session-back client-no-session 's/^class IconOverlay/val stale = PackageInstaller::class\nclass IconOverlay/' "${client}"
red client-permission-back client-permission-moved 's|<uses-permission android:name="android.permission.WAKE_LOCK" />|&<uses-permission android:name="android.permission.CHANGE_OVERLAY_PACKAGES" />|' AndroidManifest.xml
red icons-uid-system icons-own-uid 's|package="org.lineageos.pcwaylandicons"|& android:sharedUserId="android.uid.system"|' "${icons_manifest}"
red icons-readme-gone icons-readme 's/PcWaylandIcons/PcWaylandIco/g' README.md
red tile-gone tile-fallback 's/fun iconFileFor(shortcut: AppShortcut): File {/fun iconFileForGone(shortcut: AppShortcut): File {/' src/org/lineageos/pcwayland/AppCatalog.kt
red unit-test-gone slot-unit-test 's/fun anAppKeepsItsSlotWhenOthersComeAndGo()/fun gone()/' core/tests/org/lineageos/pcwayland/core/IconSlotsTest.kt
red slot-readme-gone slot-readme 's/placeholder slots/slots/' README.md

# The holder has no screen (owner order 2027-01-02): each anchor of the rule.
holder=src/org/lineageos/pcwayland/AppsActivity.kt
red holder-no-refresh holder-refreshes 's/ShortcutSync(context).run()/Unit/' "${holder}"
red holder-stays holder-closes 's/finish()/Unit/' "${holder}"
red holder-theme-gone holder-no-ui-theme 's/Theme.NoDisplay/Theme.Material/' AndroidManifest.xml
red holder-list-back holder-no-list 's/^\(.*finish()\)/val list: ListView? = null\n\1/' "${holder}"
red holder-content-back holder-no-content 's/^\(.*finish()\)/setContentView(0)\n\1/' "${holder}"
red holder-menu-back holder-no-refresh-button 's/^\(.*finish()\)/fun onCreateOptionsMenu() = Unit\n\1/' "${holder}"
red holder-string-back holder-no-refresh-string 's|</resources>|<string name="apps_refresh">Refresh</string></resources>|' res/values/strings.xml

# No SELinux change: the split needs no allow rule, so the patch set touches no policy file.
icons_patch=("${setdir}"/0019-*.patch)
[ -f "${icons_patch[0]}" ] || die "no PcWayland patch 0019 (the icons package)"
if grep -hE '^(diff --git|\+\+\+) .*(\.te|file_contexts|seapp_contexts|sepolicy)' "${icons_patch[0]}"; then
    die "the icons package patch changes SELinux policy: it must need no rule"
fi

echo 'l59 tests passed'
