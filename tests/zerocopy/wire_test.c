// SPDX-License-Identifier: MPL-2.0
// Host test of the L2 wire protocol: header validation, a file descriptor that
// survives the socket with its inode intact, and the abstract-socket connect.
#define _GNU_SOURCE
#include "../../gpu/zerocopy/wire.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

static int failures;

static void check(int condition, const char *what) {
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", what);
        failures++;
    }
}

static struct l2_header valid_header(void) {
    struct l2_header header = {
        .magic = L2_WIRE_MAGIC,
        .version = L2_WIRE_VERSION,
        .role = L2_ROLE_EXPORT,
        .width = 256,
        .height = 256,
        .format = L2_WIRE_FORMAT_RGBA8888,
        .stride_px = 256,
        .bpp = L2_WIRE_BPP,
        .inode = 42,
    };
    return header;
}

static void rejects(struct l2_header header, const char *field) {
    const char *why = NULL;
    check(l2_validate(&header, &why) == -1, "an invalid header was accepted");
    check(why != NULL && strcmp(why, field) == 0, field);
}

int main(void) {
    const char *why = NULL;
    struct l2_header header = valid_header();
    check(l2_validate(&header, &why) == 0, "the valid header was rejected");

    header = valid_header();
    header.magic = 0;
    rejects(header, "magic");
    header = valid_header();
    header.version = 2;
    rejects(header, "version");
    header = valid_header();
    header.role = 7;
    rejects(header, "role");
    header = valid_header();
    header.width = 0;
    rejects(header, "width");
    header = valid_header();
    header.height = L2_WIRE_MAX_DIM + 1;
    rejects(header, "height");
    header = valid_header();
    header.format = 5;
    rejects(header, "format");
    header = valid_header();
    header.bpp = 2;
    rejects(header, "bpp");
    header = valid_header();
    header.stride_px = 128;
    rejects(header, "stride_px");
    header = valid_header();
    header.stride_px = L2_WIRE_MAX_STRIDE + 1;
    rejects(header, "stride_px");

    // The descriptor keeps its identity across the socket.
    char path[] = "/tmp/l2-wire-XXXXXX";
    int fd = mkstemp(path);
    check(fd >= 0, "cannot create the temporary file");
    if (fd >= 0) {
        struct stat before, after;
        check(fstat(fd, &before) == 0, "cannot stat the temporary file");
        int pair[2];
        check(socketpair(AF_UNIX, SOCK_STREAM, 0, pair) == 0, "socketpair");
        header = valid_header();
        check(l2_send(pair[0], &header, fd) == 0, "l2_send");
        struct l2_header received;
        int received_fd = -1;
        check(l2_recv(pair[1], &received, &received_fd) == 0, "l2_recv");
        check(received_fd >= 0, "no descriptor was received");
        check(memcmp(&received, &header, sizeof(header)) == 0, "the header changed in flight");
        check(fstat(received_fd, &after) == 0, "cannot stat the received descriptor");
        check(before.st_ino == after.st_ino, "the received descriptor is another file");
        close(received_fd);
        close(pair[0]);
        close(pair[1]);
        close(fd);
        unlink(path);
    }

    // The abstract socket used on the device: listen, connect, exchange a header.
    char name[64];
    snprintf(name, sizeof(name), "l2-wire-test-%d", (int)getpid());
    int listener = l2_listen(name);
    check(listener >= 0, "l2_listen on an abstract name");
    if (listener >= 0) {
        pid_t child = fork();
        check(child >= 0, "fork");
        if (child == 0) {
            int peer = accept(listener, NULL, NULL);
            if (peer < 0) _exit(1);
            struct l2_header got;
            int got_fd = -1;
            if (l2_recv(peer, &got, &got_fd) != 0) _exit(2);
            if (got.width != 256 || got_fd < 0) _exit(3);
            if (write(peer, "k", 1) != 1) _exit(4);
            _exit(0);
        }
        int sock = l2_connect(name);
        check(sock >= 0, "l2_connect to the abstract name");
        if (sock >= 0) {
            int pair[2];
            socketpair(AF_UNIX, SOCK_STREAM, 0, pair);
            char path2[] = "/tmp/l2-wire-2-XXXXXX";
            int fd2 = mkstemp(path2);
            header = valid_header();
            check(l2_send(pair[0], &header, fd2) == 0, "l2_send for the abstract test");
            struct l2_header forwarded;
            int forwarded_fd = -1;
            check(l2_recv(pair[1], &forwarded, &forwarded_fd) == 0, "l2_recv for the abstract test");
            check(l2_send(sock, &forwarded, forwarded_fd) == 0, "forward to the listener");
            char ack = 0;
            check(read(sock, &ack, 1) == 1 && ack == 'k', "the listener acknowledged");
            close(forwarded_fd);
            close(fd2);
            unlink(path2);
            close(pair[0]);
            close(pair[1]);
            close(sock);
        }
        int status = 0;
        waitpid(child, &status, 0);
        check(WIFEXITED(status) && WEXITSTATUS(status) == 0, "the listener child failed");
        close(listener);
    }

    if (failures != 0) {
        fprintf(stderr, "wire tests: %d failure(s)\n", failures);
        return 1;
    }
    printf("wire tests passed\n");
    return 0;
}
