// SPDX-License-Identifier: MPL-2.0
#define _GNU_SOURCE
#include "wire.h"

#include <errno.h>
#include <stddef.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static int fill_address(struct sockaddr_un *address, const char *name) {
    size_t len = strlen(name);
    if (len == 0 || len >= sizeof(address->sun_path)) return -1;
    memset(address, 0, sizeof(*address));
    address->sun_family = AF_UNIX;
    memcpy(address->sun_path + 1, name, len); /* sun_path[0] stays NUL: abstract */
    return (int)(offsetof(struct sockaddr_un, sun_path) + 1 + len);
}

int l2_validate(const struct l2_header *header, const char **why) {
    const char *ignored = NULL;
    if (why == NULL) why = &ignored;
    if (header->magic != L2_WIRE_MAGIC) { *why = "magic"; return -1; }
    if (header->version != L2_WIRE_VERSION) { *why = "version"; return -1; }
    if (header->role != L2_ROLE_EXPORT && header->role != L2_ROLE_IMPORT) { *why = "role"; return -1; }
    if (header->width == 0 || header->width > L2_WIRE_MAX_DIM) { *why = "width"; return -1; }
    if (header->height == 0 || header->height > L2_WIRE_MAX_DIM) { *why = "height"; return -1; }
    if (header->format != L2_WIRE_FORMAT_RGBA8888) { *why = "format"; return -1; }
    if (header->bpp != L2_WIRE_BPP) { *why = "bpp"; return -1; }
    if (header->stride_px < header->width || header->stride_px > L2_WIRE_MAX_STRIDE) {
        *why = "stride_px";
        return -1;
    }
    return 0;
}

int l2_send(int sock, const struct l2_header *header, int fd) {
    struct iovec iov = {.iov_base = (void *)header, .iov_len = sizeof(*header)};
    char control[CMSG_SPACE(sizeof(int))];
    memset(control, 0, sizeof(control));
    struct msghdr message = {
        .msg_iov = &iov,
        .msg_iovlen = 1,
        .msg_control = control,
        .msg_controllen = sizeof(control),
    };
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&message);
    cmsg->cmsg_level = SOL_SOCKET;
    cmsg->cmsg_type = SCM_RIGHTS;
    cmsg->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(cmsg), &fd, sizeof(fd));
    ssize_t sent;
    do {
        sent = sendmsg(sock, &message, MSG_NOSIGNAL);
    } while (sent < 0 && errno == EINTR);
    return sent == (ssize_t)sizeof(*header) ? 0 : -1;
}

int l2_recv(int sock, struct l2_header *header, int *fd) {
    struct iovec iov = {.iov_base = header, .iov_len = sizeof(*header)};
    char control[CMSG_SPACE(sizeof(int))];
    memset(control, 0, sizeof(control));
    struct msghdr message = {
        .msg_iov = &iov,
        .msg_iovlen = 1,
        .msg_control = control,
        .msg_controllen = sizeof(control),
    };
    ssize_t got;
    do {
        got = recvmsg(sock, &message, MSG_WAITALL | MSG_CMSG_CLOEXEC);
    } while (got < 0 && errno == EINTR);
    if (got != (ssize_t)sizeof(*header)) return -1;
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&message);
    if (cmsg == NULL || cmsg->cmsg_level != SOL_SOCKET || cmsg->cmsg_type != SCM_RIGHTS) return -1;
    memcpy(fd, CMSG_DATA(cmsg), sizeof(*fd));
    return 0;
}

int l2_listen(const char *name) {
    struct sockaddr_un address;
    int len = fill_address(&address, name);
    if (len < 0) return -1;
    int sock = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (sock < 0) return -1;
    if (bind(sock, (struct sockaddr *)&address, (socklen_t)len) != 0 ||
        listen(sock, 1) != 0) {
        close(sock);
        return -1;
    }
    return sock;
}

int l2_connect(const char *name) {
    struct sockaddr_un address;
    int len = fill_address(&address, name);
    if (len < 0) return -1;
    int sock = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (sock < 0) return -1;
    if (connect(sock, (struct sockaddr *)&address, (socklen_t)len) != 0) {
        close(sock);
        return -1;
    }
    return sock;
}
