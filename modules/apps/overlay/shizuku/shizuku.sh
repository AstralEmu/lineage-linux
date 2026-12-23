#!/system/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Starts the Shizuku server as the init service's own process. exec replaces
# this shell, so the JVM is the service's main process: init SIGKILLs the
# whole cgroup as soon as the main process exits, which is why the forking
# starter shipped in the APK cannot be used here.
#
# The server is a plain app_process JVM (no app process, no class loader of
# an installed package): its linker namespace searches /system/lib64 and
# /system_ext/lib64 only, so the three libraries are installed there and
# -Dshizuku.library.path names that directory. The APK's parent directory
# is the package id, which the fork's server derives from CLASSPATH.
cd / || exit 1
apk=/system/priv-app/moe.shizuku.privileged.api/Shizuku.apk
libdir=/system/lib64
[ -d "$libdir" ] || libdir=/system/lib
if [ ! -f "$apk" ]; then
    echo "shizuku-server: $apk is missing" >&2
    exit 1
fi
export CLASSPATH=$apk
exec /system/bin/app_process \
    -Djava.class.path=$apk \
    -Dshizuku.library.path=$libdir \
    /system/bin --nice-name=shizuku_server rikka.shizuku.server.ShizukuService
