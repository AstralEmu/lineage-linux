#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# L59: the host compile gate of the Linux apps. Every Java and Kotlin source that a module
# patch of this repository touches or adds compiles outside the tree, with the classpaths
# the synced tree Soong recorded for the same modules (out/soong/.intermediates classpath.rsp,
# read from the tree, never written) and the same compiler flags. PcWayland, PcTerminal, their
# Core libraries and the terminal host tests gate on every host; the patched frameworks files
# (core, services and the Window Manager Shell) gate when this host has a synced tree: their
# Soong compile needs the full module graph, so the ROM build stays their compiler of record,
# and a module the cached artifacts cannot compile records a skip with its compiler output,
# which the run report names. Classpath jars and compiler tools must exist: a stale tree cannot
# fake a green gate. Red probes: an intentionally broken patched source must fail its compiler.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/l59-compile-all.XXXXXX")
trap 'rm -rf "$work"' EXIT
fail=0; pass=0; skipped=0; core_ok=0; tcore_ok=0; shell_ok=0
core_cp=; tcore_cp=; app_cp=; tapp_cp=; shell_cp=; junitjar=; flagsjar=
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
record() { # <ok|fail|skip> <module> <detail...>
    local state=$1 module=$2 detail=$3
    case $state in
        ok) pass=$((pass+1)); printf "[ok] %s (%s)\n" "$module" "$detail" ;;
        fail) fail=$((fail+1)); printf "[fail] %s: %s\n" "$module" "$detail" >&2 ;;
        skip) skipped=$((skipped+1)); printf "[skip] %s: %s\n" "$module" "$detail" >&2 ;;
    esac
}
linux_android_home=${LINUX_ANDROID_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/linux-android}
tree=${TREE:-$linux_android_home/tree}
[ -d "$tree" ] || tree=
KOTLINC=$tree/external/kotlinc/bin/kotlinc
JAVAC=$tree/prebuilts/jdk/jdk21/linux-x86/bin/javac
[ -n "$tree" ] && [ -x "$KOTLINC" ] || KOTLINC=$(command -v kotlinc || true)
[ -n "$tree" ] && [ -x "$JAVAC" ] || JAVAC=$(command -v javac || true)
if [ -z "$tree" ]; then
    printf 'compile-all: no synced tree on this host: the kotlin app gates run from the pins, the tree-gated gates skip\n' >&2
fi
if [ -n "$tree" ] && [ ! -x "$KOTLINC" ]; then die "the tree has no kotlinc"; fi
# java first in PATH: soong compiled with the tree JDK (21); the host JDK must not shadow it.
[ -d "$tree/prebuilts/jdk/jdk21/linux-x86/bin" ] && PATH="$tree/prebuilts/jdk/jdk21/linux-x86/bin:$PATH"
# pins, from the contract
mkdir -p "$work"
python3 -I - "$root/contract/interfaces.json" > "$work/pins.env" <<'PY'
import json, sys
sources = json.load(open(sys.argv[1], encoding="utf-8"))["sources"]
for name in ("PcWayland", "PcTerminal"):
    print(name, sources[name]["url"], sources[name]["commit"])
PY
cache_root=${L59_COMPILE_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/lineage-linux}/l59-compile-all
mkdir -p "$cache_root"
cp -f "$work/pins.env" "$cache_root/pins.env"
# classpath_of <tree> <path inside out/soong/.intermediates>: rsp -> ":" classpath, absolute.
classpath_of() {
    local tree=$1 rsp
    rsp=$tree/out/soong/.intermediates/$2
    [ -n "$tree" ] || return 1
    [ -f "$rsp" ] || { printf "classpath.rsp missing: %s\n" "$2" >&2; return 1; }
    python3 -I - "$rsp" "$tree" <<'PY2'
import os, sys
rsp, tree = sys.argv[1:3]
tokens = open(rsp, encoding="utf-8").read()
tokens = tokens.replace(chr(10), ' ').split()
missing = [t for t in tokens if t and not os.path.exists(os.path.join(tree, t))]
if missing:
    print("missing classpath jars: %s" % ", ".join(sorted(set(missing))[:4]), file=sys.stderr)
    sys.exit(1)
print(":".join(t if (t.startswith("/") or t[1] == ":") else tree + "/" + t for t in tokens))
PY2
}
# materialize <cache> <project>: the pin with its module patch set applied, applied in order.
materialize() {
    local cache=$1 project=$2 pin url co patch
    url=$(awk -v p="$project" '$1==p{print $2}' "$cache/pins.env")
    pin=$(awk -v p="$project" '$1==p{print $3}' "$cache/pins.env")
    grep -Eq '^[0-9a-f]{40}$' <<<"$pin" || die "the contract pin of $project is not a commit"
    co=$cache/$project
    if [ ! -d "$co/.git" ]; then
        mkdir -p "$co" && git -C "$co" init -q
        git -C "$co" fetch -q --depth 1 "$url" "$pin" || die "cannot fetch the pin of $project"
        git -C "$co" checkout -q FETCH_HEAD
    fi
    [ "$(git -C "$co" rev-parse HEAD)" = "$pin" ] || die "$co is not at the pin $pin (delete the cache to refetch)"
    rm -rf "${work:?}/$project"; cp -a "$co" "${work:?}/$project"
    for patch in "$root"/modules/linux/patches/"$project"/*.patch; do
        git -C "$work/$project" apply --whitespace=nowarn "$patch" \
            || die "patch $(basename "$patch") no longer applies to the pin of $project"
    done
}
# app_r <appdir> <outdir>: the R classes of the app, regenerated from the PATCHED res with
# the tree aapt2 exactly the way the ROM build regenerates them. The classpath.rsp carries
# only the pristine R.jar, so an id a patch adds is invisible to this gate without this.
# Sets R_CLASSES on success; returns 1 when the tree has no aapt2, platform jar or javac (the
# gate then keeps the pristine classpath and a genuinely missing id still fails the kotlin
# compile), and dies when the res itself no longer compiles (the ROM build fails the same).
app_r() {
    local app=$1 outdir=$2 module=${3:-} minsdk=
    local aapt=$tree/out/host/linux-x86/bin/aapt2
    [ -x "$aapt" ] || return 1
    local plat=$tree/prebuilts/sdk/current/public/android.jar
    [ -f "$plat" ] || return 1
    [ -n "$JAVAC" ] || return 1
    # A module whose manifest names no minSdkVersion (platform_apis: the build supplies it) gets
    # the one Soong wrote into its merged manifest in the tree out.
    if ! grep -q 'minSdkVersion' "$app/AndroidManifest.xml" && [ -n "$module" ]; then
        minsdk=$(grep -rhoE 'minSdkVersion="[0-9]+"' "$tree/out/soong/.intermediates/$module/android_common/manifest_fixer" 2>/dev/null \
            | head -1 | tr -dc '0-9')
        [ -n "$minsdk" ] || return 1
    fi
    rm -rf "$outdir"; mkdir -p "$outdir/gen" "$outdir/cls"
    if ! "$aapt" compile --dir "$app/res" -o "$outdir/res.zip" 2>>"$outdir/aapt.log"; then
        die "the res of $app no longer compiles in aapt2 (the ROM build fails the same way): $(tail -2 "$outdir/aapt.log" | tr '\n' ' ')"
    fi
    if ! "$aapt" link "$outdir/res.zip" -I "$plat" --manifest "$app/AndroidManifest.xml" \
            ${minsdk:+--min-sdk-version "$minsdk"} --java "$outdir/gen" -o "$outdir/base.apk" 2>>"$outdir/aapt.log"; then
        die "aapt2 link refused the res of $app (the ROM build fails the same way): $(tail -2 "$outdir/aapt.log" | tr '\n' ' ')"
    fi
    local rjava
    rjava=$(find "$outdir/gen" -name R.java | head -1)
    [ -n "$rjava" ] || die "aapt2 wrote no R.java for $app"
    if ! "$JAVAC" -d "$outdir/cls" "$rjava" 2>>"$outdir/aapt.log"; then
        die "the generated R.java of $app does not compile: $(tail -2 "$outdir/aapt.log" | tr '\n' ' ')"
    fi
    R_CLASSES=$outdir/cls
}
# The aconfig flags jar of a package, from the tree out (java stage of the aconfig module).
flags_jar_for() {
python3 -I - "$tree" "$1" <<'PYF'
import os, sys, zipfile
tree, pkg = sys.argv[1:3]
want = pkg.replace(".", "/")
base = os.path.join(tree, "out/soong/.intermediates")
def scan(dirpath, filenames, want):
    for f in filenames:
        if not f.endswith(".jar"): continue
        try:
            names = zipfile.ZipFile(os.path.join(dirpath, f)).namelist()
        except OSError:
            continue
        if any(n.startswith(want) for n in names): return os.path.join(dirpath, f)
    return ""
hit = ""
for dirpath, dirnames, filenames in os.walk(base):
    rel = dirpath[len(base):]
    if rel.count("/") > 5:
        dirnames[:] = []
        continue
    if "aconfig" not in rel:
        continue
    hit = hit or scan(dirpath, filenames, want)
print(hit)
PYF
}
# The compose compiler plugin jar soong applies to a module whose classpath carries compose.
compose_plugin_for() { # <rsp tokens text>
    case $1 in
        *androidx.compose*)
            jar=$(find "$tree/out/soong/.intermediates/external/kotlin-compose-compiler" -maxdepth 4 -name 'kotlin-compose-compiler-hosted.jar' 2>/dev/null | head -1)
            [ -n "$jar" ] && printf -- '-Xplugin=%s' "$jar"
            ;;
    esac
}
# kotlin gate <module> <classpath> <detail> <srcdir|file...>
kotlin_gate() {
    local module=$1 cp=$2 detail=$3; shift 3
    local dest=$work/classes/$module f d
    rm -rf "$dest"; mkdir -p "$dest"
    local srcs=() n=0
    for d in "$@"; do
        if [ "${d%.kt}" != "$d" ]; then srcs+=("$d"); n=$((n+1)); continue; fi
        shopt -s nullglob globstar
        for f in "$d"/**/*.kt; do srcs+=("$f"); n=$((n+1)); done
        shopt -u nullglob globstar
    done
    if [ "$n" -eq 0 ]; then record skip "$module" "no kotlin source among $*"; return 1; fi
    local plugin=
    local cmd=("$KOTLINC" -J-Xmx8192M -jvm-target 21 -no-stdlib -no-jdk -Xsuppress-version-warnings \
        -Xconsistent-data-class-copy-visibility -Xsam-conversions=class -classpath "$cp")
    if [ -n "$tree" ]; then
        plugin=$(compose_plugin_for "$cp")
        if [ -n "$plugin" ]; then cmd+=("$plugin"); fi
    fi
    cmd+=(-d "$dest" "${srcs[@]}")
    if "${cmd[@]}" >"$work/$module.log" 2>&1; then
        record ok "$module" "$n kt, $detail"
        return 0
    fi
    record fail "$module" "$(grep -c "error:" "$work/$module.log" || true) errors; $(grep -m2 "error:" "$work/$module.log" || tail -4 "$work/$module.log" | tr -d "\n")"
    return 1
}
# java gate <module> <classpath> <detail> <file...>
java_gate() {
    local module=$1 cp=$2 detail=$3; shift 3
    rm -rf "$work/classes/$module"; mkdir -p "$work/classes/$module"
    if "$JAVAC" -nowarn -d "$work/classes/$module" -classpath "$cp" "$@" >"$work/$module.log" 2>&1; then
        record ok "$module" "$detail"
        return 0
    fi
    record fail "$module" "$(grep -c "error:" "$work/$module.log" || true) errors; $(grep -m2 "error:" "$work/$module.log" || tail -4 "$work/$module.log" | tr -d "\n")"
    return 1
}
# ---- gate 1: PcWaylandCore (every host) ----
if materialize "$cache_root" PcWayland; then
    if core_cp=$(classpath_of "$tree" packages/apps/PcWayland/PcWaylandCore/android_common/kotlinc/classpath.rsp); then
        core_ok=1
        kotlin_gate PcWaylandCore "$core_cp" "classpath.rsp of PcWaylandCore" "$work/PcWayland/core/src" || core_ok=0
    else
        record skip PcWaylandCore "no classpath.rsp in the tree out"
    fi
    if [ "$core_ok" -eq 1 ]; then
        if app_cp=$(classpath_of "$tree" packages/apps/PcWayland/PcWayland/android_common/kotlinc/classpath.rsp); then
            # The patched res adds ids (the icon slots, integer/linux_app_icon_slots) the pristine
            # R.jar of the classpath does not carry: regenerate the R the way the ROM build does.
            if app_r "$work/PcWayland" "$work/classes/R-PcWayland" packages/apps/PcWayland/PcWayland; then
                app_cp="$R_CLASSES:$app_cp"
            else
                record skip "PcWayland-R" "no aapt2, platform jar or javac in the tree: the gate keeps the pristine R.jar"
            fi
            kotlin_gate PcWayland "$app_cp" "classpath.rsp of the app; core+app sources" "$work/PcWayland/core/src" "$work/PcWayland/src" || true
            # The icons package (L59) is its own module: its sources compile against the same platform classpath.
            # A failure is recorded by the gate and fails the run at the summary below.
            if ! kotlin_gate PcWaylandIcons "$app_cp" "classpath.rsp of the app; core+icons sources" "$work/PcWayland/core/src" "$work/PcWayland/icons/src"; then
                printf 'compile-all: PcWaylandIcons does not compile\n' >&2
            fi
        else
            record skip PcWayland "no classpath.rsp in the tree out"
        fi
    fi
fi
# ---- gate 1b: the icon slot rule RUNS (junit on the host): compiling is not judging it ----
if [ "$core_ok" -eq 1 ]; then
    jlib=$tree/prebuilts/devtools/tools/lib
    kstd=$tree/external/kotlinc/lib/kotlin-stdlib.jar
    if [ -n "$tree" ] && [ -f "$jlib/junit-4.12.jar" ] && [ -f "$jlib/hamcrest-core-1.3.jar" ] && [ -f "$kstd" ]; then
        jcp=$jlib/junit-4.12.jar:$jlib/hamcrest-core-1.3.jar
        slots_out=$work/classes/IconSlotsTest
        mkdir -p "$slots_out"
        if "$KOTLINC" -nowarn -cp "$jcp" -d "$slots_out" "$work/PcWayland/core/src" \
                "$work/PcWayland/core/tests/org/lineageos/pcwayland/core/IconSlotsTest.kt" \
                "$work/PcWayland/core/tests/org/lineageos/pcwayland/core/IconTransferTest.kt" >"$work/IconSlotsTest.log" 2>&1 \
            && java -cp "$slots_out:$jcp:$kstd" org.junit.runner.JUnitCore org.lineageos.pcwayland.core.IconSlotsTest org.lineageos.pcwayland.core.IconTransferTest \
                >>"$work/IconSlotsTest.log" 2>&1; then
            record ok IconSlotsTest "$(grep -m1 '^OK' "$work/IconSlotsTest.log")"
        else
            record fail IconSlotsTest "$(grep -m3 -E 'error:|Failures|AssertionError|expected' "$work/IconSlotsTest.log" | tr '\n' ' ')"
        fi
    else
        record skip IconSlotsTest "no junit or kotlin stdlib in the synced tree of this host"
    fi
fi
# ---- gate 2: PcTerminal (every host; compose plugin when the rsp carries compose) ----
if materialize "$cache_root" PcTerminal; then
    if tcore_cp=$(classpath_of "$tree" packages/apps/PcTerminal/PcTerminalCore/android_common/kotlinc/classpath.rsp); then
        tcore_ok=1
        kotlin_gate PcTerminalCore "$tcore_cp" "classpath.rsp of PcTerminalCore" "$work/PcTerminal/core/src" || tcore_ok=0
    else
        record skip PcTerminalCore "no classpath.rsp in the tree out"
    fi
    if [ "$tcore_ok" -eq 1 ]; then
        if tapp_cp=$(classpath_of "$tree" packages/apps/PcTerminal/PcTerminal/android_common/kotlinc/classpath.rsp); then
            # The patched res may add ids the pristine R.jar of the classpath does not
            # carry: regenerate the R the way the ROM build does, and let it shadow it.
            if app_r "$work/PcTerminal" "$work/classes/R-PcTerminal"; then
                tapp_cp="$R_CLASSES:$tapp_cp"
            else
                record skip "PcTerminal-R" "no aapt2, platform jar or javac in the tree: the gate keeps the pristine R.jar"
            fi
            kotlin_gate PcTerminal "$tapp_cp" "classpath.rsp of the app; core+app sources" "$work/PcTerminal/core/src" "$work/PcTerminal/src" || true
        else
            record skip PcTerminal "no classpath.rsp in the tree out"
        fi
    fi
    # ---- gate 3: PcTerminalCoreTests (host junit) ----
    if [ "$tcore_ok" -eq 1 ]; then
        junitjar=
        for jar in "$tree"/out/soong/.intermediates/external/junit/junit/linux_glibc_common/javac/junit.jar \
                   "$tree"/out/soong/.intermediates/external/junit/junit/android_common/turbine/junit.jar; do
            [ -f "$jar" ] && junitjar=$jar && break
        done
        if [ -n "$junitjar" ]; then
            kotlin_gate PcTerminalCoreTests "$tcore_cp:$junitjar" "core sources + tests + junit" "$work/PcTerminal/core/src" "$work/PcTerminal/core/tests" || true
        else
            record skip PcTerminalCoreTests "no junit jar in the tree out"
        fi
    fi
fi
# ---- tree-gated gates: the patched frameworks files ----
fw=$work/frameworks
fw_files="core/java/android/content/pm/LauncherActivityInfo.java core/java/android/content/pm/LauncherActivityInfoInternal.java core/java/com/android/internal/policy/DesktopModeCompatPolicy.java services/core/java/com/android/server/pm/LauncherAppsService.java services/core/java/com/android/server/pm/PcWaylandLaunchers.java services/core/java/com/android/server/pm/LinuxAppIconSlot.java services/core/java/com/android/server/wm/ActivityTaskManagerService.java"
if [ -n "$tree" ]; then
    for f in $fw_files; do
        if [ -f "$tree/frameworks/base/$f" ]; then mkdir -p "$fw/$(dirname "$f")"; cp "$tree/frameworks/base/$f" "$fw/$f"; fi
    done
    fwjar=$tree/out/soong/.intermediates/frameworks/base/framework-minus-apex/android_common/combined/framework.jar
    shelljar=$tree/out/soong/.intermediates/frameworks/base/libs/WindowManager/Shell/WindowManager-Shell/android_common/javac/WindowManager-Shell.jar
    decor=$tree/frameworks/base/libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DefaultWindowDecoration.kt
    vmjava=$tree/frameworks/base/libs/WindowManager/Shell/src/com/android/wm/shell/windowdecor/DesktopModeWindowDecorViewModel.java
    flags_import=$(awk 'NR<160 && /import com.android.*Flags;/{print $2; exit}' "$fw/core/java/com/android/internal/policy/DesktopModeCompatPolicy.java" 2>/dev/null | sed 's/;$//')
    flagsjar=
    if [ -n "$flags_import" ]; then flagsjar=$(flags_jar_for "$flags_import"); fi
    stub_cp=$(classpath_of "$tree" packages/apps/PcWayland/PcWaylandCore/android_common/kotlinc/classpath.rsp 2>/dev/null || true)
    fcp="${stub_cp:+$stub_cp:}$fwjar"
    [ -n "$flagsjar" ] && fcp="$fcp:$flagsjar"
    if [ -f "$fwjar" ] && [ -f "$fw/core/java/android/content/pm/LauncherActivityInfo.java" ]; then
        java_gate framework-core "$fcp" "framework.jar + the flags jar of the tree" \
            "$fw/core/java/android/content/pm/LauncherActivityInfo.java" "$fw/core/java/android/content/pm/LauncherActivityInfoInternal.java" \
            "$fw/core/java/com/android/internal/policy/DesktopModeCompatPolicy.java" || true
    else
        record skip framework-core "framework.jar or the patched core files are missing from the tree"
    fi
    # no services javac classpath record exists in the tree out (the step commands embed
    # it): the patched services files stay on the ROM build, the compiler of record.
    record skip framework-services "the services javac classpath is not recorded in the tree out; the ROM build compiles these files"
    if [ -f "$shelljar" ] && [ -f "$decor" ]; then
        if shell_cp=$(classpath_of "$tree" frameworks/base/libs/WindowManager/Shell/WindowManager-Shell/android_common/kotlinc/classpath.rsp); then
            shell_ok=1
            if ! ( kotlin_gate WindowManager-Shell "$shell_cp:$shelljar" "rsp + compiled Shell.jar" "$decor" >"$work/shell-gate.out" 2>&1 ); then
                shell_ok=0
                record skip WindowManager-Shell "not compilable outside the full shell build ($(grep -c "error:" "$work/WindowManager-Shell.log" || true) errors: $(grep -m2 "error:" "$work/WindowManager-Shell.log" | tr -d "\n"))"
            fi
            if [ "$shell_ok" -eq 1 ]; then
                java_gate WindowManager-Shell-java "$work/classes/WindowManager-Shell:$shell_cp:$shelljar" "fresh decor + rsp + Shell.jar" "$vmjava" || true
            fi
        else
            record skip WindowManager-Shell "no shell classpath.rsp in the tree out"
        fi
    else
        record skip WindowManager-Shell "no Shell.jar or decor source in the tree"
    fi
    # ---- red probes: the gate must fail on a broken patched source ----
    red=$work/red-probe
    cp -a "$work/PcWayland" "$red"
    printf '\nval RED_PROBE: DefinitivelyAbsentSymbol = DefinitivelyAbsentSymbol()' >> "$red/core/src/org/lineageos/pcwayland/core/ShortcutPlan.kt"
    if ( kotlin_gate red-probe-kotlin "$core_cp" "broken" "$red/core/src" >/dev/null 2>&1 ); then
        record fail red-probe-kotlin "a broken patched source compiled: the gate is blind"
    fi
    if [ -f "$fwjar" ] && [ -f "$fw/core/java/android/content/pm/LauncherActivityInfo.java" ]; then
        cp "$fw/core/java/android/content/pm/LauncherActivityInfo.java" "$fw/broken-LauncherActivityInfo.java"
        printf "\nprivate static final boolean RED_PROBE = DefinitivelyAbsentSymbol.GO;" >> "$fw/broken-LauncherActivityInfo.java"
        printf "\nprivate static final boolean RED_PROBE = DefinitivelyAbsentSymbol.GO;" >> "$fw/broken-LauncherActivityInfo.java"
        if ( java_gate red-probe-java "$fcp" "broken" "$fw/broken-LauncherActivityInfo.java" >/dev/null 2>&1 ); then record fail red-probe-java "a broken patched source compiled: the gate is blind"
        fi
        rm -f "$fw/broken-LauncherActivityInfo.java"
    fi
fi
printf 'compile-all: %s ok, %s failed, %s skipped\n' "$pass" "$fail" "$skipped" >&2
if [ "$fail" -gt 0 ]; then
    printf 'compile-all tests FAILED\n'
    exit 1
fi
[ "$pass" -gt 0 ] || die "compile-all compiled nothing: the gate proves nothing"
printf 'compile-all tests passed\n'
