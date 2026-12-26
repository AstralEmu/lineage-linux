// SPDX-License-Identifier: MPL-2.0
// Message exchanged over the abstract unix socket between the Android probe and
// the chroot producer. One file descriptor (the dma-buf) travels with the header;
// the inode recorded by the owner proves that both sides handle the same buffer.
#ifndef L2_WIRE_H
#define L2_WIRE_H

#include <stdint.h>

#define L2_WIRE_MAGIC 0x435A324Cu /* "L2ZC" */
#define L2_WIRE_VERSION 1u
#define L2_WIRE_MAX_DIM 4096u
#define L2_WIRE_MAX_STRIDE 16384u
#define L2_WIRE_FORMAT_RGBA8888 1u /* AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R8G8B8A8_UNORM */
#define L2_WIRE_BPP 4u

/* Role names the side that owns (allocated) the buffer. */
enum l2_role { L2_ROLE_EXPORT = 1, L2_ROLE_IMPORT = 2 };

struct l2_header {
    uint32_t magic;
    uint32_t version;
    uint32_t role;
    uint32_t width;
    uint32_t height;
    uint32_t format;
    uint32_t stride_px;
    uint32_t bpp;
    uint64_t inode;
    uint32_t reserved[8];
};

/* 0 when the header is usable, otherwise -1 and *why names the field. */
int l2_validate(const struct l2_header *header, const char **why);
/* Send the header and fd over a connected socket. 0 on success, -1 on error. */
int l2_send(int sock, const struct l2_header *header, int fd);
/* Receive the header and its fd. 0 on success, -1 on error. */
int l2_recv(int sock, struct l2_header *header, int *fd);
/* Listen on or connect to the abstract socket name (no leading NUL). -1 on error. */
int l2_listen(const char *name);
int l2_connect(const char *name);

#endif
