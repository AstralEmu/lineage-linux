#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L60: Discover, the Linux app store of the postmarketOS/Alpine image.
#
#   image/build-image.sh must carry the app store packages as their own slice:
#   discover and its native apk backend (Alpine v3.25 community, the Alpine
#   pairing of the pmOS v26.12 channel), and Flatpak with its Discover backend
#   as the fallback of L60. The image configures the Flathub remote at build
#   time and ships the apk-first filter (image/apk-first-filter.sh) whose
#   service and path units keep the apk sources ahead of Flatpak. The Steam
#   package stays refused.
#   The filter itself is judged over fixture files: the apk identities win
#   where the same AppStream identity is served (case-insensitive, the
#   .desktop suffix of the Alpine catalog form stripped), the package index of
#   the repositories decides what apk truly serves (a stale catalog identity
#   filters nothing), and a run over already-filtered data rewrites nothing.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l38-test.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
failures=0
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }
no() { printf "FAIL: %s\n" "$*" >&2; failures=$((failures + 1)); }
script=$root/image/build-image.sh
filter_script=$root/image/apk-first-filter.sh
[ -f "$script" ] || die "image/build-image.sh is missing"
[ -f "$filter_script" ] || die "image/apk-first-filter.sh is missing"

# ---- static ------------------------------------------------------------------------------
bash -n "$script" || die "build-image.sh has a syntax error"
bash -n "$filter_script" || die "apk-first-filter.sh has a syntax error"
bash -n "$0" || die "$0 has a syntax error"
printf "static: bash -n ok\n"
if command -v shellcheck >/dev/null 2>&1; then
	cd "$root"
	shellcheck -x image/build-image.sh image/apk-first-filter.sh tests/l38/test.sh \
		|| die "shellcheck refused the scripts"
else
	engine=
	for candidate in podman docker; do
		command -v "$candidate" >/dev/null && { engine=$candidate; break; }
	done
	[ -n "$engine" ] || die "shellcheck is absent and no podman or docker exists here"
	cd "$root"
	"$engine" run --rm -v "$PWD:/mnt:ro" -w /mnt docker.io/koalaman/shellcheck:v0.12.0 -x \
		image/build-image.sh image/apk-first-filter.sh tests/l38/test.sh \
		|| die "shellcheck refused the scripts"
fi
printf "static: shellcheck ok\n"

# ---- the package list of the image -------------------------------------------------------
list_of() { # the comma list printed by the named function of build-image.sh
	awk -v name="$1" '
		index($0, name "()") == 1 { inside = 1 }
		inside && match($0, /printf "[^"]*"/) { print substr($0, RSTART + 8, RLENGTH - 9); exit }
	' "$script"
}
base=$(list_of packages_postmarketos)
apps=$(list_of packages_appstore)
[ -n "$base" ] || no "packages_postmarketos() of build-image.sh prints no package list"
if [ -z "$apps" ]; then
	apps='<missing>'
	no "packages_appstore() of build-image.sh prints no package list: the app store slice is missing"
fi
printf "list: %s\n" "$base,$apps"

case "$base,$apps" in
	*,,* | ,* | *, ) no "the package list holds an empty package token" ;;
esac

# required: the system floor and the app store; the subject is comma padded, so
# the first and the last token of the list match too
for want in alpine-base postmarketos-base-systemd postmarketos-keys \
	discover discover-backend-apk flatpak flatpak-lang discover-backend-flatpak; do
	case ",$base,$apps," in
		*,"$want",*) ;;
		*) no "$want: expected in the package list of build-image.sh" ;;
	esac
done

# refused: the image must not preinstall Steam
case ",$base,$apps," in
	*,"steam",*) no "steam must not be a package of the image" ;;
esac

# the default apk repository of the project stays
grep -q '^apk_repo=https://astralemu.github.io/lineage-linux/apk/' "$script" \
	|| no "the default apk repository of the project (astralemu.github.io) is not declared anymore"

# the Flathub remote is configured at build time, behind an overridable default
grep -Fq 'flatpak_remote_url=https://dl.flathub.org/repo/flathub.flatpakrepo' "$script" \
	|| no "build-image.sh declares no flathub remote default"

# ---- the share side files of the image (the apk-first units and the filter) ---------------
for side in "\$share/apk-first-filter.service" "\$share/apk-first-filter.path" "\$share/apk-first-filter"; do
	grep -Fq "$side" "$script" || no "build-image.sh does not generate the side file $side"
done
grep -Fq "cp \"\$here/apk-first-filter.sh\" \"\$share/apk-first-filter\"" "$script" \
	|| no "build-image.sh does not ship image/apk-first-filter.sh as the share side file"
grep -Fq 'ExecStart=/usr/libexec/apk-first-filter' "$script" \
	|| no "build-image.sh points the apk-first service at nothing"
grep -Fq 'PathChanged=/var/lib/flatpak/appstream/flathub/%ARCH%' "$script" \
	|| no "build-image.sh embeds no arch placeholder for the apk-first path unit"

# ---- gen_steps: the flatpak wiring with and without a remote ------------------------------
gen_steps_plain() { python3 image/gen_steps.py --out "$work/steps.json" --packages "alpine-base,bash" \
	--http-base http://10.0.2.2:1 >/dev/null; }
gen_steps_flatpak() { python3 image/gen_steps.py --out "$work/steps-flatpak.json" \
	--packages "alpine-base,flatpak" --http-base http://10.0.2.2:1 \
	--flatpak-remote-url https://dl.flathub.org/repo/flathub.flatpakrepo >/dev/null; }
wiring_check() { python3 - "$work/steps.json" "$work/steps-flatpak.json" <<'PY'
import json
import sys

plain, flatpak = (json.load(open(p)) for p in (sys.argv[1], sys.argv[2]))
flatpak_steps = " ".join(step for step, _ in flatpak)
for want in (
    "flatpak --system remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo",
    "apk-first-filter",
):
    if want not in flatpak_steps:
        sys.exit("the flatpak run of gen_steps.py misses: " + want)
for want in (
    "multi-user.target.wants/apk-first-filter.service",
    "multi-user.target.wants/apk-first-filter.path",
    "uname -m",
):
    if want not in flatpak_steps:
        sys.exit("the flatpak wiring of gen_steps.py misses: " + want)
plain_steps = " ".join(step for step, _ in plain)
if "remote-add" in plain_steps or "apk-first-filter" in plain_steps:
    sys.exit("gen_steps.py adds flatpak steps without --flatpak-remote-url")
PY
}
if ! gen_steps_plain || ! gen_steps_flatpak; then
	no "gen_steps.py refuses one of its two runs"
elif ! wiring_check; then
	no "gen_steps.py: $?"
else
	printf "gen_steps: flatpak wiring ok\n"
fi

# ---- the apk-first filter over fixture files ---------------------------------------------
fixtures=$work/apk-first
mkdir -p "$fixtures/cache" "$fixtures/repo" "$fixtures/appstream/flathub/aarch64/active"

# the flatpak catalog (minified on one line, as flathub materializes it): one
# app the apk serves (case difference), one with the .desktop shape of the
# Alpine ids, one apk does not serve, one a stale catalog entry would match
flatpak_xml='<?xml version="1.0"?><components><component type="desktop-application"><id>org.videolan.VLC</id><pkgname>vlc-flatpak</pkgname><name>VLC</name></component><component><id>Xorg.Mate.Calculator</id><pkgname>mate-calc-flatpak</pkgname><name>Calc</name></component><component><id>org.flathub.OnlyFlathub</id><pkgname>only</pkgname><name>Only</name></component><component><id>org.stale.Apk</id><pkgname>stale-flatpak</pkgname><name>Stale</name></component></components>'
printf '%s' "$flatpak_xml" | gzip -c > "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz"
printf '%s' "$flatpak_xml" | gzip -c > "$fixtures/appstream/flathub/aarch64/active/appstream.xml.gz"

# the alpine catalog: the same identities with the .desktop suffix of one id,
# and the stale one, so the index gate is the only thing that protects it
alpine_xml='<components><component type="desktop-application"><id>org.videolan.vlc</id><pkgname>vlc</pkgname><name>VLC</name></component><component><id>xorg.mate.calculator.desktop</id><pkgname>mate-calc</pkgname><name>Calc</name></component><component><id>org.stale.apk</id><pkgname>stale</pkgname><name>Stale</name></component></components>'
printf '%s' "$alpine_xml" | gzip -c > "$fixtures/catalog.xml.gz"
printf '{\n  "urls": [\n    "file://%s/catalog.xml.gz"\n  ]\n}\n' "$fixtures" > "$fixtures/alpine-appstream-data.json"

# the package index of the apk sources: the identities they really serve
printf 'P:vlc\nV:3.0\n\n' > "$fixtures/APKINDEX"
printf 'P:mate-calc\nV:4.0\n\n' >> "$fixtures/APKINDEX"
tar -czf "$fixtures/repo/APKINDEX.tar.gz" -C "$fixtures" APKINDEX
printf 'file://%s/repo\n' "$fixtures" > "$fixtures/repositories"

# an index that serves none of the catalog (the no-overlap case)
mkdir -p "$fixtures/repo-empty" "$fixtures/empty/src"
printf 'P:nothing\nV:1.0\n\n' > "$fixtures/empty/src/APKINDEX"
tar -czf "$fixtures/repo-empty/APKINDEX.tar.gz" -C "$fixtures/empty/src" APKINDEX
printf 'file://%s/repo-empty\n' "$fixtures" > "$fixtures/repositories-empty"

# the flatpak stub records the client calls and answers what the filter asks
mkdir -p "$fixtures/bin"
cat > "$fixtures/bin/flatpak" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >> "$APK_FIRST_CALL_LOG"
case "$2" in
	remotes) printf 'flathub\n' ;;
esac
exit 0
STUB
chmod +x "$fixtures/bin/flatpak"

filter_log() { # <file>: the recorded flatpak remote-modify calls
	awk '/remote-modify/ { n++ } END { print n + 0 }' "$1"
}

run() { # <name> <env assignments...>: one filter run over the fixture layout
	local name=$1
	shift
	: > "$work/calls"
	if env "$@" APK_FIRST_CALL_LOG="$work/calls" PATH="$fixtures/bin:$PATH" \
		sh "$filter_script" > "$work/out.log" 2>&1; then
		printf "filter: %s ok\n" "$name"
	else
		no "$name: apk-first-filter failed"
		sed 's/^/  /' "$work/out.log" | tail -5
	fi
}

# 1. the apk identities win, and the run settles on its own output
# 0. with no metadata of the remote materialized yet, the first run materializes it
mkdir -p "$fixtures/appstream/boot/flathub/otherarch/active"
mkdir -p "$fixtures/bin"
: > "$work/boot-calls"
if env APK_FIRST_CATALOG_JSON="$fixtures/alpine-appstream-data.json" \
	APK_FIRST_REPOSITORIES="$fixtures/repositories" APK_FIRST_CATALOG_CACHE="$fixtures/cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream-boot" APK_FIRST_FILTER_FILE="$fixtures/filter-boot" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400 APK_FIRST_CALL_LOG="$work/boot-calls" \
	PATH="$fixtures/bin:$PATH" sh "$filter_script" > "$work/boot.log" 2>&1; then
	printf "filter: first boot materialization ok\n"
else
	no "first-boot materialization: apk-first-filter failed"
	sed 's/^/  /' "$work/boot.log" | tail -3
fi
grep -Fq 'update --appstream flathub' "$work/boot-calls" \
	|| no "the first boot did not ask flatpak to materialize the appstream ($(tr '\n' ' ' < "$work/boot-calls"))"

run first APK_FIRST_CATALOG_JSON="$fixtures/alpine-appstream-data.json" \
	APK_FIRST_REPOSITORIES="$fixtures/repositories" APK_FIRST_CATALOG_CACHE="$fixtures/cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream" APK_FIRST_FILTER_FILE="$fixtures/filter" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400
want_filter=$(printf '%s\n' 'deny app/org.videolan.VLC' 'deny app/Xorg.Mate.Calculator' | sort)
[ "$(sort "$fixtures/filter" 2>/dev/null)" = "$want_filter" ] \
	|| no "the filter file is not the two apk-served identities (got: $(sort "$fixtures/filter" 2>/dev/null | tr '\n' ' '))"
if grep -Fqi 'org.videolan.vlc' <(gzip -dc "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz"); then
	no 'the apk-served VLC identity stayed in the flathub appstream'
fi
if grep -Fqi 'Xorg.Mate.Calculator' <(gzip -dc "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz"); then
	no 'the apk-served calculator identity stayed in the flathub appstream'
fi
grep -Fq 'org.flathub.OnlyFlathub' <(gzip -dc "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz") \
	|| no 'the identity apk does not serve left the flathub appstream'
grep -Fq 'org.stale.Apk' <(gzip -dc "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz") \
	|| no 'a stale catalog identity filtered the flatpak app although the index does not serve it'
if grep -Fqi 'org.videolan.vlc' <(gzip -dc "$fixtures/appstream/flathub/aarch64/active/appstream.xml.gz"); then
	no 'the legacy appstream file kept the apk-served identity'
fi
[ "$(filter_log "$work/calls")" = 1 ] || no "the flatpak remote-modify runs $(filter_log "$work/calls") times, expected once"
grep -Fq "remote-modify --filter=$fixtures/filter flathub" "$work/calls" \
	|| no "the flatpak client was not pointed at the filter file ($(tr '\n' ' ' < "$work/calls"))"

digest1=$(sha256sum "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz" | cut -d' ' -f1)
filter_time=$(stat -c %Y "$fixtures/filter")
run settle APK_FIRST_CATALOG_JSON="$fixtures/alpine-appstream-data.json" \
	APK_FIRST_REPOSITORIES="$fixtures/repositories" APK_FIRST_CATALOG_CACHE="$fixtures/cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream" APK_FIRST_FILTER_FILE="$fixtures/filter" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400
digest2=$(sha256sum "$fixtures/appstream/flathub/aarch64/active/appstream2.xml.gz" | cut -d' ' -f1)
[ "$digest2" = "$digest1" ] || no 'the settled run rewrote the appstream metadata'
[ "$(stat -c %Y "$fixtures/filter")" = "$filter_time" ] || no 'the settled run rewrote the filter file'
[ "$(filter_log "$work/calls")" = 0 ] || no 'the settled run touched the flatpak remote again'

# 2. no overlap at all: nothing is filtered, the empty filter file is still written
run no-overlap APK_FIRST_CATALOG_JSON="$fixtures/alpine-appstream-data.json" \
	APK_FIRST_REPOSITORIES="$fixtures/repositories-empty" APK_FIRST_CATALOG_CACHE="$fixtures/cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream" APK_FIRST_FILTER_FILE="$fixtures/filter-empty" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400
[ -s "$fixtures/filter-empty" ] && no 'an index serving nothing of the catalog still filtered something'
[ "$(filter_log "$work/calls")" = 1 ] || no 'the empty filter was not recorded on the remote'

# 3. no index at all: the apk-first rule stays open, Flatpak untouched
run no-index APK_FIRST_CATALOG_JSON="$fixtures/alpine-appstream-data.json" \
	APK_FIRST_REPOSITORIES="$work/no-repositories" APK_FIRST_CATALOG_CACHE="$fixtures/cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream" APK_FIRST_FILTER_FILE="$fixtures/filter-no-index" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400
[ ! -e "$fixtures/filter-no-index" ] || no 'a run without any apk index still wrote a filter file'

# 4. no catalog reachable: the rule stays open, the metadata untouched
printf '{\n  "urls": [\n    "file:///nothing-here/Components.xml.gz"\n  ]\n}\n' > "$fixtures/alpine-empty.json"
mkdir -p "$fixtures/appstream-untouched/flathub/aarch64/active"
printf '%s' "$flatpak_xml" | gzip -c > "$fixtures/appstream-untouched/flathub/aarch64/active/appstream2.xml.gz"
untouched=$(sha256sum "$fixtures/appstream-untouched/flathub/aarch64/active/appstream2.xml.gz" | cut -d' ' -f1)
run no-catalog APK_FIRST_CATALOG_JSON="$fixtures/alpine-empty.json" \
	APK_FIRST_REPOSITORIES="$fixtures/repositories" APK_FIRST_CATALOG_CACHE="$fixtures/no-cache" \
	APK_FIRST_APPSTREAM_ROOT="$fixtures/appstream-untouched" APK_FIRST_FILTER_FILE="$fixtures/filter-no-catalog" \
	APK_FIRST_REMOTE=flathub APK_FIRST_MAX_AGE=86400
now=$(sha256sum "$fixtures/appstream-untouched/flathub/aarch64/active/appstream2.xml.gz" | cut -d' ' -f1)
[ "$now" = "$untouched" ] || no 'a run without any catalog rewrote the flatpak appstream'

if [ "$failures" -gt 0 ]; then
	printf "FAIL: %s check(s) failed\n" "$failures"
	exit 1
fi
printf "l38 tests passed\n"
