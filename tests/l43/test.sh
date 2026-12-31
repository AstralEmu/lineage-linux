#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# DRM and platform-security check: Widevine stays L3 (the only level available on
# a custom ROM) and SELinux stays Enforcing. It measures only getprop and the
# dumpsys of the Widevine IDrmFactory HAL (default_security_level + the OEMCrypto
# build string), and never opens, installs or reads any application.
# Run it against the current console for the baseline, then again on the first
# ROM that carries the targeted SELinux rule of the container-engine domain: the
# result must not change.
#
# usage: ADB_SERIAL=<adb serial> bash tests/l43/test.sh [--selftest]
#   --selftest feeds the parser canned L3/L1/empty dumpsys text and expects
#   pass/fail/pass-of-failure accordingly: it proves the parser bites.
set -euo pipefail
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
pass() { printf 'PASS: %s\n' "$1"; }

assert_level3() { # <widevine-dumpsys-text>; exit 0 iff the two L3 evidences agree
    local text=$1 level oem
    [ -n "$text" ] || { printf 'FAIL: empty widevine dumpsys text\n' >&2; return 1; }
    level=$(printf '%s\n' "$text" | sed -n "s/^ *default_security_level: '\(L[0-9][0-9]*\)'.*/\1/p" | head -n 1)
    oem=$(printf '%s\n' "$text" | sed -n 's/.*OEMCrypto Level\([0-9][0-9]*\).*/\1/p' | head -n 1)
    [ -n "$level" ] || { printf 'FAIL: no default_security_level line\n' >&2; return 1; }
    [ "$level" = L3 ] || { printf 'FAIL: widevine default_security_level=%s, expected L3\n' "$level" >&2; return 1; }
    [ -n "$oem" ] || { printf 'FAIL: no OEMCrypto level line in the HAL dump\n' >&2; return 1; }
    [ "$oem" = 3 ] || { printf 'FAIL: OEMCrypto Level%s disagrees with default_security_level=%s\n' "$oem" "$level" >&2; return 1; }
    return 0
}

if [ "${1:-}" = --selftest ]; then
    text=$(cat <<'L3S'
widevine_cdm_properties:
  default_security_level: 'L3'
  oemcrypto_build_info: 'OEMCrypto Level3 Code Feb  2 2023 05:22:43 28924 ARM 64bit APIv17.1'
L3S
)
    assert_level3 "$text" || die 'selftest: L3 canned sample is rejected'
    text=$(cat <<'L1S'
widevine_cdm_properties:
  default_security_level: 'L1'
  oemcrypto_build_info: 'OEMCrypto Level1 Code Nov  1 2021 05:22:43 28924 ARM 64bit APIv17.1'
L1S
)
    if assert_level3 "$text"; then die 'selftest: L1 canned sample is accepted'; fi
    if assert_level3 ""; then die 'selftest: empty sample is accepted'; fi
    pass 'selftest (L3 accepted, L1 and empty rejected)'
    exit 0
fi

SERIAL=${ADB_SERIAL:?set ADB_SERIAL to the adb serial of the console}
adb() { command adb -s "$SERIAL" "$@" </dev/null; }

# Criterion A: device reachable, SELinux still enforcing, Widevine L3.
[ "$(adb get-state 2>/dev/null)" = device ] || die "no adb device with serial $SERIAL (plug the console and enable USB debugging)"
enforce=$(adb shell getenforce 2>/dev/null | tr -d '\r')
[ "$enforce" = Enforcing ] || die "SELinux is ${enforce:-unreadable}, not Enforcing: the targeted rule must not move the platform to permissive"
rom=$(adb shell getprop ro.astraloid.version 2>/dev/null | tr -d '\r')
[ -n "$rom" ] || die 'ro.astraloid.version is empty: not an Astraloid ROM, record the build identity another way'
dump=$(adb shell dumpsys android.hardware.drm.IDrmFactory/widevine 2>/dev/null | tr -d '\r')
if ! assert_level3 "$dump"; then
    adb shell service list 2>/dev/null | grep -F 'android.hardware.drm.IDrmFactory/widevine' >/dev/null         || printf 'note: the IDrmFactory/widevine HAL is not registered; the dump was empty\n' >&2
    exit 1
fi
pass 'SELinux Enforcing'
pass 'widevine L3 (default_security_level=L3 and OEMCrypto Level3, dumpsys of the HAL)'
printf 'rom=%s fingerprint=%s\n' "$rom" "$(adb shell getprop ro.build.fingerprint 2>/dev/null | tr -d '\r')"

printf 'DRM check passed on rom=%s\n' "$rom"
exit 0  # never fall through into the canned selftest samples below

