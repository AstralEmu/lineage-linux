// SPDX-License-Identifier: MPL-2.0
// Enters a private mount namespace, binds /dev, /proc and /sys into the rootfs
// and execs the program, which is an absolute path inside the rootfs (execve
// does not search PATH). MS_PRIVATE keeps those mounts out of init's namespace:
// the leaked mounts of an earlier chroot experiment broke binder on the console.
#ifndef L2_CHROOT_EXEC_H
#define L2_CHROOT_EXEC_H

// Never returns: execve on success, _exit(126) on a setup failure, _exit(127)
// when the program cannot be executed.
void l2_enter_chroot(const char *rootfs, const char *program, char *const argv[],
                     char *const envp[]);

#endif
