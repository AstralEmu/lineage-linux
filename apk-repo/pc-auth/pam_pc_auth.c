/* SPDX-License-Identifier: Apache-2.0
 * pc-auth: the PAM module behind sudo inside the containers (ticket L67).
 *
 * The image carries no password for sudo - the shipped passwordless sudoers is
 * exactly what this replaces. The authority is the device credential of the
 * human, confirmed in PcTerminal while the terminal is on screen, one approval
 * standing for one command (Defaults timestamp_timeout=0 of the sudoers).
 *
 * The module says its version, a fresh nonce and the tty on the pc-auth socket
 * the daemon serves (containerd/PROTOCOL.md, "Sudo authorisation"), blocks on
 * the one reply and maps it: an ok carrying the same nonce is PAM_SUCCESS,
 * everything else (refusal, another nonce, a broken line, a hang-up or a
 * timeout) is PAM_AUTH_ERR: sudo stays closed. Nothing is stored, nothing is
 * cached, nothing is shown.
 *
 * The server must be outside the container: the daemon runs in another pid
 * namespace, so SO_PEERCRED reports its pid as 0 here. A server whose pid is
 * visible lives inside the container, where any process can bind that path:
 * it is no broker and is refused before the request (nonce, tty) is sent. The
 * host test of the suite can only run its fake broker in its own pid
 * namespace; its build says so with -DPC_AUTH_TEST_ALLOW_LOCAL_PEER, which no
 * package build defines.
 *
 * Argument: socket=PATH (default /dev/socket/pc-auth). The host test of the
 * suite (modules/linux/tests/l67) substitutes its own broker with it; nothing
 * else is configurable on purpose. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#define PAM_SM_AUTH
#define PAM_SM_SETCRED
#include <security/pam_appl.h>
#include <security/pam_modules.h>

#define PC_AUTH_VERSION 1
#define NONCE_HEX 32
#define REPLY_MAX 512
#define REPLY_TIMEOUT_S 35 /* above the 30 s the broker of the daemon owns */
#define DEFAULT_SOCKET "/dev/socket/pc-auth"

/* One \n-terminated line, without it, NUL ended; 0, or -1 on disconnect or overflow. */
static int read_line(int fd, char *out, size_t cap)
{
	size_t len = 0;
	while (len < cap - 1) {
		char ch;
		ssize_t n;
		do
			n = read(fd, &ch, 1);
		while (n < 0 && errno == EINTR);
		if (n <= 0)
			return -1;
		if (ch == '\n') {
			out[len] = 0;
			return 0;
		}
		out[len++] = ch;
	}
	return -1;
}

static int write_all(int fd, const void *text, size_t len)
{
	const char *p = text;
	while (len) {
		ssize_t n = write(fd, p, len);
		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0)
			return -1;
		p += n;
		len -= (size_t)n;
	}
	return 0;
}

/* NONCE_HEX hex characters of fresh random; -1 on a blocked or short read. */
static int fresh_nonce(char out[NONCE_HEX + 1])
{
	unsigned char raw[NONCE_HEX / 2];
	int fd = open("/dev/urandom", O_RDONLY);
	if (fd < 0)
		return -1;
	ssize_t got = 0;
	while (got < (ssize_t)sizeof raw) {
		ssize_t n = read(fd, (char *)raw + got, sizeof raw - (size_t)got);
		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0) {
			close(fd);
			return -1;
		}
		got += n;
	}
	close(fd);
	static const char hex[] = "0123456789abcdef";
	for (int i = 0; i < NONCE_HEX / 2; i++) {
		out[2 * i] = hex[raw[i] >> 4];
		out[2 * i + 1] = hex[raw[i] & 15];
	}
	out[NONCE_HEX] = 0;
	return 0;
}

/* The character just past "key": of a member of a small JSON object, or NULL. */
static const char *member(const char *text, const char *key)
{
	char pattern[48];
	snprintf(pattern, sizeof pattern, "\"%s\"", key);
	const char *found = strstr(text, pattern);
	while (found) {
		const char *p = found + strlen(pattern);
		while (*p == ' ' || *p == '\t')
			p++;
		if (*p == ':') {
			p++;
			while (*p == ' ' || *p == '\t')
				p++;
			return p;
		}
		found = strstr(p, pattern);
	}
	return NULL;
}

/* The string value of a member copied into out; -1 when absent or too long. */
static int string_member(const char *text, const char *key, char *out, size_t cap)
{
	const char *p = member(text, key);
	if (!p || *p != '"')
		return -1;
	p++;
	size_t len = 0;
	while (*p && *p != '"') {
		if (*p == '\\' && p[1])
			p++;
		/* Only the flat JSON the daemon writes reaches here; a control byte is a refusal. */
		if (len + 1 >= cap || (unsigned char)*p < 0x20u)
			return -1;
		out[len++] = *p++;
	}
	if (*p != '"')
		return -1;
	out[len] = 0;
	return 0;
}

/* The boolean of a member, 1 or 0; -1 when absent or of another kind. */
static int bool_member(const char *text, const char *key)
{
	const char *p = member(text, key);
	if (!p)
		return -1;
	if (!strncmp(p, "true", 4))
		return 1;
	if (!strncmp(p, "false", 5))
		return 0;
	return -1;
}

/* The tty of the command, or "none": a name for the daemon's log only, it never
 * reaches the prompt. Characters a path would carry, so the line stays one object. */
static void tty_of(pam_handle_t *pamh, char *out, size_t cap)
{
	const void *item = NULL;
	if (pam_get_item(pamh, PAM_TTY, &item) == PAM_SUCCESS && item
		&& ((const char *)item)[0]) {
		snprintf(out, cap, "%s", (const char *)item);
	} else if (ttyname_r(STDIN_FILENO, out, cap) != 0) {
		snprintf(out, cap, "none");
	}
	for (size_t i = 0; out[i] && i + 1 < cap; i++)
		if (!((out[i] >= 'a' && out[i] <= 'z') || (out[i] >= 'A' && out[i] <= 'Z')
			|| (out[i] >= '0' && out[i] <= '9') || out[i] == '/' || out[i] == '_'
			|| out[i] == '-' || out[i] == '.'))
			out[i] = '_';
}

int pam_sm_authenticate(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	(void)flags;
	char socket_path[108] = DEFAULT_SOCKET; /* sockaddr_un.sun_path is 108 on Linux */
	for (int i = 0; i < argc; i++)
		if (!strncmp(argv[i], "socket=", 7)) {
			if (strlen(argv[i] + 7) >= sizeof socket_path)
				return PAM_AUTH_ERR; /* nothing configurable here is that long */
			strcpy(socket_path, argv[i] + 7);
		}

	char nonce[NONCE_HEX + 1];
	if (fresh_nonce(nonce))
		return PAM_AUTH_ERR;
	char tty[64];
	tty_of(pamh, tty, sizeof tty);

	char request[176 + NONCE_HEX + sizeof tty];
	int len = snprintf(request, sizeof request,
		"{\"v\":%d,\"nonce\":\"%s\",\"tty\":\"%s\"}\n",
		PC_AUTH_VERSION, nonce, tty);
	if (len < 0 || (size_t)len >= sizeof request)
		return PAM_AUTH_ERR;

	int fd = socket(AF_UNIX, SOCK_STREAM, 0);
	if (fd < 0)
		return PAM_AUTH_ERR;
	struct sockaddr_un addr;
	memset(&addr, 0, sizeof addr);
	addr.sun_family = AF_UNIX;
	snprintf(addr.sun_path, sizeof addr.sun_path, "%s", socket_path);
	if (connect(fd, (struct sockaddr *)&addr, sizeof addr)) {
		close(fd);
		return PAM_AUTH_ERR;
	}
#ifndef PC_AUTH_TEST_ALLOW_LOCAL_PEER
	struct ucred peer;
	socklen_t peer_len = sizeof peer;
	if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &peer_len) || peer.pid != 0) {
		close(fd);
		return PAM_AUTH_ERR;
	}
#endif
	/* A module that cannot bound its wait must not wait: a failed option is a refusal. */
	struct timeval wait = { REPLY_TIMEOUT_S, 0 };
	if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait)
		|| setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &wait, sizeof wait)) {
		close(fd);
		return PAM_AUTH_ERR;
	}
	if (write_all(fd, request, (size_t)len)) {
		close(fd);
		return PAM_AUTH_ERR;
	}
	char reply[REPLY_MAX];
	int failed = read_line(fd, reply, sizeof reply);
	close(fd);
	if (failed)
		return PAM_AUTH_ERR;

	char theirs[NONCE_HEX + 1];
	int ok = bool_member(reply, "ok");
	const char *version = member(reply, "v");
	/* The version is the one integer 1: it reads alone, whatever the writer's spacing. */
	if (ok != 1 || !version || version[0] != '1' || (version[1] >= '0' && version[1] <= '9')
		|| string_member(reply, "nonce", theirs, sizeof theirs)
		|| strcmp(theirs, nonce))
		return PAM_AUTH_ERR;
	return PAM_SUCCESS;
}

/* Nothing to set: the approval lives for the one pam_authenticate that asked it. */
int pam_sm_setcred(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	(void)pamh;
	(void)flags;
	(void)argc;
	(void)argv;
	return PAM_IGNORE;
}

