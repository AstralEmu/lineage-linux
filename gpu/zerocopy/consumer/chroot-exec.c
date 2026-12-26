// SPDX-License-Identifier: MPL-2.0
#define _GNU_SOURCE
#include "chroot-exec.h"

#include <errno.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>

static void make_dir(const char *path) {
    if (mkdir(path, 0755) != 0 && errno != EEXIST) {
        fprintf(stderr, "chroot: warning: cannot create %s\n", path);
    }
}

void l2_enter_chroot(const char *rootfs, const char *program, char *const argv[],
                     char *const envp[]) {
    if (program[0] != '/') {
        fprintf(stderr, "chroot: %s is not an absolute path\n", program);
        _exit(126);
    }
    char device[1024], proc[1024], sys[1024];
    snprintf(device, sizeof(device), "%s/dev", rootfs);
    snprintf(proc, sizeof(proc), "%s/proc", rootfs);
    snprintf(sys, sizeof(sys), "%s/sys", rootfs);
    make_dir(device);
    make_dir(proc);
    make_dir(sys);
    if (unshare(CLONE_NEWNS) != 0) _exit(126);
    mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL);
    mount("/dev", device, NULL, MS_BIND | MS_REC, NULL);
    mount("proc", proc, "proc", 0, NULL);
    mount("/sys", sys, NULL, MS_BIND | MS_REC, NULL);
    if (chroot(rootfs) != 0 || chdir("/") != 0) _exit(126);
    // After chroot, the program path is relative to the rootfs: /usr/bin/x, not
    // <rootfs>/usr/bin/x.
    execve(program, argv, envp);
    _exit(127);
}
