#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L25: the self-decorated windows contract against the live pins, and against the
# synced tree when this host has one. Everything temporary stays in TMPDIR; the
# tree is only read (git apply --check writes nothing).
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l25-test.XXXXXX")
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# ---- the pins -----------------------------------------------------------------------------
read -r pcw_url pcw_pin frameworks_pin < <(python3 -I - "$root/contract/interfaces.json" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
print(sources["PcWayland"]["url"], sources["PcWayland"]["commit"], sources["frameworks"]["commit"])
PY
)
for pin in "$pcw_pin" "$frameworks_pin"; do
    grep -Eq "^[0-9a-f]{40}$" <<< "$pin" || die "the contract pin $pin is not a commit"
done

cache="${L25_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux/l25}"
checkout=$cache/PcWayland
if [ ! -d "$checkout/.git" ]; then
    mkdir -p "$checkout"
    git -C "$checkout" init -q
    git -C "$checkout" fetch -q --depth 1 "$pcw_url" "$pcw_pin"
    git -C "$checkout" checkout -q FETCH_HEAD
fi
[ "$(git -C "$checkout" rev-parse HEAD)" = "$pcw_pin" ] || die "PcWayland is not at the pin $pcw_pin"

# ---- the live app side of the contract -----------------------------------------------------
grep -Fq 'android:name="org.lineageos.desktop.PROPERTY_SELF_DECORATED"' "$checkout/AndroidManifest.xml" \
    || die "the manifest self-decorated property is gone from the pin"
grep -Fq 'android:value="true"' "$checkout/AndroidManifest.xml" \
    || die "the manifest property is not true"
grep -Fq 'class SelfDecoratedWindowActivity : WindowActivity()' \
    "$checkout/src/org/lineageos/pcwayland/SelfDecoratedWindowActivity.kt" \
    || die "SelfDecoratedWindowActivity is gone from the pin"
grep -Fq 'true to Frame(SelfDecoratedWindowActivity::class.java, captionDp = 0)' \
    "$checkout/src/org/lineageos/pcwayland/WindowHub.kt" \
    || die "the self-decorated frame lost its zero caption reservation"

# ---- the patch against the pin fixtures ----------------------------------------------------
repo=$work/frameworks
manuscript=core/java/com/android/internal/policy/DesktopModeCompatPolicy.java
decor=libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DefaultWindowDecoration.kt
vm=libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DesktopModeWindowDecorViewModel.java
for rel in "$manuscript" "$decor" "$vm"; do
    mkdir -p "$repo/$(dirname "$rel")"
    cp "$root/modules/linux/tests/l25/fixtures/frameworks/$rel" "$repo/$rel"
done
git -C "$repo" init -q -b pin
git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@localhost commit -qm pin
patch=$(ls "$root"/modules/linux/patches/frameworks/0003-*.patch)
git -C "$repo" apply --check "$patch" || die "the patch does not apply to the pin fixtures"
git -C "$repo" apply "$patch"

# ---- the checks, then proof that they bite -------------------------------------------------
python3 -I "$root/modules/linux/tests/l25/check_l25.py" "$repo" \
    "$root/modules/linux/tests/l25/fixtures/pcwayland"
sed 's|org.lineageos.desktop.PROPERTY_SELF_DECORATED|org.lineageos.desktop.PROPERTY_NOT_SELF_DECORATED|' "$repo/$manuscript" > "$repo/.policy-mutated"
mv "$repo/.policy-mutated" "$repo/$manuscript"
if python3 -I "$root/modules/linux/tests/l25/check_l25.py" "$repo" \
    "$root/modules/linux/tests/l25/fixtures/pcwayland" >/dev/null 2>&1; then
    die "a mutated policy passed the checks"
fi

# ---- the synced tree, when this host has one: read-only ------------------------------------
tree="${TREE_FRAMEWORKS:-${ASTRALOID_HOME:-$HOME/.cache/astraloid}/tree/frameworks/base}"
if [ -e "$tree/.git" ]; then
    [ "$(git -C "$tree" rev-parse HEAD)" = "$frameworks_pin" ] \
        || die "the synced frameworks/base is not at the pin $frameworks_pin"
    for rel in "$manuscript" "$decor" "$vm"; do
        git -C "$tree" show "HEAD:$rel" | cmp -s - "$root/modules/linux/tests/l25/fixtures/frameworks/$rel" \
            || die "the fixture of $rel does not match the pin"
    done
    git -C "$tree" apply --check "$patch" \
        || die "the patch does not apply to the synced frameworks/base"
fi

printf 'l25 tests passed\n'