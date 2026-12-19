// SPDX-License-Identifier: MPL-2.0
// Run a command in a new mount namespace whose mounts are all private.
//
// Android's toybox has no way to change mount propagation (no
// --make-rprivate, no unshare --propagation), and a mount made under a shared
// mount is copied into every peer, init's namespace included: that is exactly
// what an unmount then propagates back. This helper does what util-linux
// unshare -m --propagation private does, with raw syscalls so it needs no
// library: an aarch64 static binary built by gpu/run-on-device.sh.
//
// usage: mountns <command> [args...]
#include <stddef.h>

#define SYS_mount 40
#define SYS_unshare 97
#define SYS_execve 221
#define SYS_write 64
#define SYS_exit 93

#define CLONE_NEWNS 0x00020000
#define MS_REC 16384
#define MS_PRIVATE (1 << 18)

static long sys6(long n, long a, long b, long c, long d, long e, long f)
{
    register long x8 __asm__("x8") = n;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x4 __asm__("x4") = e;
    register long x5 __asm__("x5") = f;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory");
    return x0;
}

static void fail(const char *what)
{
    long n = 0;
    while (what[n]) n++;
    sys6(SYS_write, 2, (long)what, n, 0, 0, 0);
    sys6(SYS_exit, 1, 0, 0, 0, 0, 0);
    for (;;) {}
}

__attribute__((used)) static void start_c(long *sp)
{
    long argc = sp[0];
    char **argv = (char **)(sp + 1);
    char **envp = argv + argc + 1;

    if (argc < 2) fail("usage: mountns <absolute command> [args...]\n");
    {
        // execve searches no PATH: a bare name would only fail later, with a
        // misleading message.
        long seen = 0;
        for (const char *p = argv[1]; *p; p++) seen += (*p == '/');
        if (!seen) fail("error: the command must be an absolute path\n");
    }
    if (sys6(SYS_unshare, CLONE_NEWNS, 0, 0, 0, 0, 0) != 0)
        fail("error: cannot create a mount namespace\n");
    // Every mount of the new namespace becomes private: nothing mounted or
    // unmounted below this point reaches another namespace.
    if (sys6(SYS_mount, 0, (long)"/", 0, MS_REC | MS_PRIVATE, 0, 0) != 0)
        fail("error: cannot make the mounts private\n");
    sys6(SYS_execve, (long)argv[1], (long)(argv + 1), (long)envp, 0, 0, 0);
    fail("error: cannot run the command\n");
}

__attribute__((naked, noreturn)) void _start(void)
{
    // sp is the only state: argc, argv and envp follow it, start_c reads them.
    __asm__ volatile("mov x0, sp\n b start_c\n");
}
