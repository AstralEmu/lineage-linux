#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L38: Discover, the Linux app store of the postmarketOS/Alpine image.
#
#   image/build-image.sh must carry the app store packages as their own slice:
#   discover and its native apk backend (Alpine v3.25 community, the Alpine
#   pairing of the pmOS v26.12 channel). No Flatpak package, no Steam package.
#   The default apk repository of the project must stay declared.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
failures=0
die() { printf "FAIL: %s\n" "$*" >&2; exit 1; }
no() { printf "FAIL: %s\n" "$*" >&2; failures=$((failures + 1)); }
script=$root/image/build-image.sh
[ -f "$script" ] || die "image/build-image.sh is missing"

# ---- static ------------------------------------------------------------------------------
bash -n "$script" || die "build-image.sh has a syntax error"
bash -n "$0" || die "$0 has a syntax error"
printf "static: bash -n ok\n"
if command -v shellcheck >/dev/null 2>&1; then
	cd "$root"
	shellcheck -x image/build-image.sh tests/l38/test.sh \
		|| die "shellcheck refused the scripts"
else
	engine=
	for candidate in podman docker; do
		command -v "$candidate" >/dev/null && { engine=$candidate; break; }
	done
	[ -n "$engine" ] || die "shellcheck is absent and no podman or docker exists here"
	cd "$root"
	"$engine" run --rm -v "$PWD:/mnt:ro" -w /mnt docker.io/koalaman/shellcheck:v0.12.0 -x \
		image/build-image.sh tests/l38/test.sh \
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
for want in alpine-base postmarketos-base-systemd postmarketos-keys discover discover-backend-apk; do
	case ",$base,$apps," in
		*,"$want",*) ;;
		*) no "$want: expected in the package list of build-image.sh" ;;
	esac
done

# refused: the image must not preinstall Flatpak or Steam
for never in flatpak steam; do
	case ",$base,$apps," in
		*,"$never",*) no "$never must not be a package of the image" ;;
	esac
done

# the default apk repository of the project stays
grep -q '^apk_repo=https://astralemu.github.io/lineage-linux/apk/' "$script" \
	|| no "the default apk repository of the project (astralemu.github.io) is not declared anymore"

if [ "$failures" -gt 0 ]; then
	printf "FAIL: %s check(s) failed\n" "$failures"
	exit 1
fi
printf "l38 tests passed\n"
