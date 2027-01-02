#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L70: the strings of PcWayland exist in every Android locale.
#
# Fetches the pinned PcWayland (contract/interfaces.json), applies the module patch set in
# file-name order and checks the patched resources with check.py: every locale of
# locales.txt (the values-<locale> directories of frameworks/base/core/res/res) and
# locales-lineage.txt (the locales only LineageOS translates) has a strings.xml with the
# keys of res/values/strings.xml, the same placeholders and no empty value. Then aapt2
# compiles every resource directory of the patched app. Each check is proven to bite on a
# mutated copy. Nothing here starts a compositor, a container or a device.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l70-test.XXXXXX")
trap 'rm -rf "${work}"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

read -r pc_url pc_pin < <(python3 -I - "${root}/contract/interfaces.json" <<'PY'
import json, sys
source = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]["PcWayland"]
print(source["url"], source["commit"])
PY
)
grep -Eq '^[0-9a-f]{40}$' <<< "${pc_pin}" || die "the PcWayland pin is not a commit"
cache=${L70_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l70}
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

prepare() { # <dest>: a pristine copy of the pin with the patch set applied
    local dest=$1 p
    rm -rf "${dest}"
    cp -a "${checkout}" "${dest}"
    for p in "${setdir}"/*.patch; do
        git -C "${dest}" apply "${p}" \
            || die "the patch ${p##*/} no longer applies to its pin"
    done
}
check() { python3 -I "${here}/check.py" "$1" "${here}/locales.txt" "${here}/locales-lineage.txt"; }

patched=${work}/patched
prepare "${patched}"
out=$(check "${patched}" 2>&1) || { printf '%s\n' "${out}" >&2; die "a locale misses a string"; }
printf '  %s\n' "${out}"

# The locale patch carries resource files only, and only translations: no English value
# of values/ changes, no code.
# The locale patch is found by its name: a patch added after it is no translation.
last=$(printf '%s\n' "${setdir}"/*-strings-every-locale.patch)
names=$(sed -n 's/^+++ b\///p' "${last}" | sort -u)
[ -n "${names}" ] || die "the last patch of the set adds no file"
python3 -I - "${last##*/}" "${names}" <<'PY' || die "the locale patch carries a file that is not a translation"
import re, sys

patch, names = sys.argv[1], sys.argv[2].split()
stray = [n for n in names if not re.fullmatch(r"res/values-[A-Za-z+-]+/strings\.xml", n)]
if stray:
    sys.exit(f"{patch} touches more than res/values-<locale>/strings.xml: {stray}")
PY
if grep -Pq '[^\x00-\x7F]' "${last}"; then
    die "${last##*/}: a non-ASCII character is written raw: the accented letters are \\uXXXX escapes"
fi

# aapt2 compiles every resource directory: a malformed values-<locale> file (a quote left
# unescaped, a bad escape) drops the locale, or fails, at build time.
aapt2=${AAPT2:-}
[ -n "${aapt2}" ] || for tree in "${TREE:-}" "${LINUX_ANDROID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android}/tree"; do
    [ -n "${tree}" ] && [ -x "${tree}/out/host/linux-x86/bin/aapt2" ] && aapt2=${tree}/out/host/linux-x86/bin/aapt2 && break
done
if [ -z "${aapt2}" ] && command -v aapt2 >/dev/null; then aapt2=$(command -v aapt2); fi
if [ -n "${aapt2}" ]; then
    count=0
    for dir in "${patched}"/res/values*/; do
        "${aapt2}" compile --dir "${dir}" -o "${work}/res.zip" >/dev/null 2>"${work}/aapt2.err" \
            || { cat "${work}/aapt2.err" >&2; die "aapt2 rejects ${dir}"; }
        count=$((count + 1))
    done
    printf '  aapt2 compiles %s resource directories\n' "${count}"
else
    printf 'l70: no aapt2 on this host: the resource directories were not compiled\n' >&2
fi

# ---- the red runs --------------------------------------------------------------------------
red() { # <label> <expected text> <mutation command...>: the check must go red for that reason
    local label=$1 want=$2 copy out status=0
    shift 2
    copy=${work}/${label}
    cp -a "${patched}" "${copy}"
    "$@" "${copy}" || die "${label}: cannot mutate the copy"
    out=$(check "${copy}" 2>&1) || status=$?
    [ "${status}" -ne 0 ] || die "${label}: the check still passes"
    grep -Fq -- "${want}" <<< "${out}" || die "${label}: no '${want}' in: $(head -n 3 <<< "${out}")"
    printf '  red %s\n' "${label}"
}
no_locale() { rm -r "$1/res/values-de"; }
no_key() { sed -i '/name="launch_failed"/d' "$1/res/values-fr/strings.xml"; }
extra_key() { sed -i 's|</resources>|    <string name="l70_extra">x</string>\n</resources>|' "$1/res/values-ja/strings.xml"; }
blank_value() { sed -i 's|\(name="app_info_open">\)[^<]*|\1|' "$1/res/values-ru/strings.xml"; }
bad_placeholder() { sed -i 's|%1\$s|%s|' "$1/res/values-it/strings.xml"; }
lost_placeholder() { sed -i 's|\(name="launch_failed">\)[^<]*|\1x|' "$1/res/values-nl/strings.xml"; }
lineage_locale() { rm -r "$1/res/values-cy"; }
not_well_formed() { sed -i '$d' "$1/res/values-es/strings.xml"; }
red missing-locale "values-de: strings.xml is missing" no_locale
red lineage-only-locale "values-cy: strings.xml is missing" lineage_locale
red missing-key "values-fr: missing key launch_failed" no_key
red unknown-key "values-ja: unknown or brand key l70_extra" extra_key
red empty-value "values-ru: app_info_open is empty" blank_value
red placeholder-renamed "values-it: uninstall_title placeholders differ" bad_placeholder
red placeholder-lost "values-nl: launch_failed placeholders differ" lost_placeholder
red malformed "values-es: not well formed" not_well_formed
echo 'l70 tests passed'
