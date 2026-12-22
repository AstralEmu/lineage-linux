#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L44: the pinned PC Launcher3 quickstep compiles against lineage-24.0's SystemUI: the module's
# Launcher3 patch set binds ROM run 50976684966's six failing references to the APIs the
# lineage-24.0 tree ships, and the Linux launcher entries of the contract stay.
#
# Fetches the pinned Launcher3 (contract/interfaces.json), applies the module patch set in
# file-name order and checks the binding: modules/linux/tests/l44/check.py holds the checks;
# this script proves each one bites by taking the binding off one anchor at a time.
#
# Nothing here builds a ROM, a jar or an APK.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l44-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r launcher_url launcher_pin < <(python3 - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["Launcher3"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${launcher_pin}" || die "the contract pin '${launcher_pin}' is not a commit"
cache=${L44_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l44}
checkout=${cache}/Launcher3
if [ ! -d "${checkout}/.git" ]; then
    mkdir -p "${checkout}"
    git -C "${checkout}" init -q
    git -C "${checkout}" fetch -q --depth 1 "${launcher_url}" "${launcher_pin}"
    git -C "${checkout}" checkout -q FETCH_HEAD
fi
[ "$(git -C "${checkout}" rev-parse HEAD)" = "${launcher_pin}" ] || die "${checkout} is not at the pin ${launcher_pin}"
[ -z "$(git -C "${checkout}" status --porcelain)" ] || die "${checkout}: the pin checkout is modified"

setdir=${root}/modules/linux/patches/Launcher3
[ -d "${setdir}" ] || die "the Launcher3 patch set is missing at ${setdir#"$root"/}"

prepare() { # <dest>: the pin with the module patch set applied
    local dest=$1 patch
    rm -rf "${dest}"
    cp -a "${checkout}" "${dest}"
    for patch in "${setdir}"/*.patch; do
        [ -e "${patch}" ] || die "the Launcher3 patch set at ${setdir#"$root"/} is empty"
        git -C "${dest}" apply "${patch}" || die "the patch ${patch##*/} no longer applies to its pin"
    done
}
check() { python3 -I "${here}/sysui_check.py" "$1"; }

# ---- the patched pin ----------------------------------------------------------------------
prepare "${work}/patched"
out=$(check "${work}/patched") || { printf '%s\n' "${out}" >&2; die "a check fails on the patched pin"; }
grep -Eq '^[0-9]+ checks, 0 failed$' <<< "${out}" || die "unexpected summary: $(printf '%s\n' "${out}" | tail -n 1)"
printf '%s\n' "${out}" | sed -n 's/^ok /  /p'
printf 'pins: Launcher3 %s\n' "${launcher_pin}"

# ---- the red runs -------------------------------------------------------------------------
# One anchor per check: the copy is mutated (or the binding taken off), and the check that guards
# it must go red, alone.
red() { # <label> <expected id> <file> <sed expression>
    local label=$1 want=$2 copy status=0 out=""
    copy=${work}/red-${label}
    prepare "${copy}"
    sed -i "${4}" "${copy}/${3}" || die "${label}: cannot mutate ${3}"
    out=$(check "${copy}") || status=$?
    [ "${status}" -ne 0 ] || die "${label}: every check still passes with ${want}'s anchor changed"
    grep -q "^FAIL ${want} " <<< "${out}" \
        || die "${label}: ${want} did not go red: $(printf '%s\n' "${out}" | sed -n 's/^FAIL /  /p')"
    printf '%s\n' "${out}" | grep '^FAIL ' | head -1 | sed 's/^/  red: /'
}

# 1. the ISystemUiProxy gap: take the SystemUiProxy binding off (patch 0001), the binder calls return
sup=${work}/red-proxy
prepare "${sup}"
git -C "${sup}" apply --reverse "${setdir}/0001-quickstep-binders-absent-from-lineage-24.patch" \
    || die "patch 0001 does not come off its pin"
out=$(check "${sup}") || status=$?
[ "${status}" -ne 0 ] || die "every check still passes without the SystemUiProxy binding"
grep -q '^FAIL phone-panel-binder ' <<< "${out}" \
    || die "taking 0001 off did not reopen the phone panel gap: $(printf '%s\n' "${out}" | sed -n 's/^FAIL /  /p')"
printf '  red: taking 0001 off reopens the SystemUI binder gaps\n'

# 2. the TIS binder binding: take 0002 off, SystemUI's close-float request has no anchor again
tis=${work}/red-tis
prepare "${tis}"
git -C "${tis}" apply --reverse "${setdir}/0002-tisbinder-close-floating-views-override.patch" \
    || die "patch 0002 does not come off its pin"
out=$(check "${tis}") || status=$?
[ "${status}" -ne 0 ] || die "every check still passes without the TIS binder binding"
grep -q '^FAIL floating-views-override ' <<< "${out}" \
    || die "taking 0002 off did not reopen the close-floating-views gap: $(printf '%s\n' "${out}" | sed -n 's/^FAIL /  /p')"
printf '  red: taking 0002 off restores the TIS binder override\n'

# 2b. the quick-actions flag: take 0004 off, the missing QuickStepContract constant is back
qa=${work}/red-quick-actions
prepare "${qa}"
git -C "${qa}" apply --reverse "${setdir}/0004-taskbar-quick-actions-absent-from-lineage-24.patch" \
    || die "patch 0004 does not come off its pin"
out=$(check "${qa}") || status=$?
[ "${status}" -ne 0 ] || die "every check still passes without the quick-actions binding"
grep -q '^FAIL quick-actions-flag ' <<< "${out}" \
    || die "taking 0004 off did not reopen the quick-actions gap: $(printf '%s\n' "${out}" | sed -n 's/^FAIL /  /p')"
printf '  red: taking 0004 off restores the missing QuickStepContract flag\n'

# 3. an entry anchor of LinuxApps.kt
red entries entry-task-prefix src/com/android/launcher3/model/LinuxApps.kt '/TASK_PREFIX = /d'

# 4. the dialog stash fallback
red stash stash-fallback quickstep/src/com/android/launcher3/taskbar/TaskbarDialogStash.kt     's/return SYSUI_STATE_DIALOG_SHOWING/return 0L/'

echo "l44 tests passed"
