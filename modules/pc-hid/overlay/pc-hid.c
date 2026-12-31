/* SPDX-License-Identifier: Apache-2.0
 * pc-hid: the ROM helper of the containers for USB HID (ticket L39).
 *
 * pc-hid builds the HID gadget of the phone in configfs (setup), binds it on
 * the USB controller when a caller enables it (enable), gives the controller
 * back to the gadget it took it from (disable), and forwards to /dev/hidg the
 * reports the containers send on the pc-hid socket (relay, the init service).
 *
 * The boot stays safe: the init service is disabled and nothing binds on boot;
 * the controller is taken only for the persist.pc_hid.enabled window (modules/
 * pc-hid/README.md). Every path answers an environment variable, so the tests
 * build the same tree the device shows.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* The standard boot keyboard of USB HID (8-byte reports: modifiers, reserved,
 * six key codes). A tool that wants another device writes another descriptor
 * into the function itself; the bytes here are never rewritten by the relay. */
static const unsigned char KEYBOARD_REPORT_DESC[] = {
	0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7,
	0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
	0x75, 0x08, 0x81, 0x03, 0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
	0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
};

static const char *const STATE_UDC = "udc=";
static const char *const STATE_GADGET = "gadget=";

static struct {
	char configfs[200]; /* /config/usb_gadget */
	char gadget_name[64]; /* pc_hid */
	char gadget[264]; /* configfs/pc_hid */
	char udc_dir[200]; /* /sys/class/udc */
	char hidg[200]; /* /dev/hidg0 */
	char state[200]; /* /data/vendor/pc-hid/state */
} paths;

static void fail(const char *what, const char *where)
{
	fprintf(stderr, "pc-hid: %s: %s: %s\n", what, where, strerror(errno));
	exit(1);
}

static void fail_text(const char *what)
{
	fprintf(stderr, "pc-hid: %s\n", what);
	exit(1);
}

static void mkdir_or_die(const char *path)
{
	if (mkdir(path, 0755) && errno != EEXIST)
		fail("mkdir", path);
}

static int is_dir(const char *path)
{
	struct stat st;
	return !stat(path, &st) && S_ISDIR(st.st_mode);
}

static int exists(const char *path)
{
	struct stat st;
	return !stat(path, &st);
}

/* Every byte of text, into a configfs value file the kernel made or into the
 * state file the caller asked to create. */
static void write_file(const char *path, const char *text, int create)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC | (create ? O_CREAT | O_TRUNC : 0), 0644);
	size_t len = strlen(text), done = 0;
	if (fd < 0)
		fail("open for write", path);
	while (done < len) {
		ssize_t n = write(fd, text + done, len - done);
		if (n <= 0) {
			if (n < 0 && errno == EINTR)
				continue;
			fail("write", path);
		}
		done += (size_t)n;
	}
	close(fd);
}

/* Only when the file exists: a missing file is not an error, so the disable
 * of an enable that never ran stays silent. */
static void write_if_present(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	if (fd < 0)
		return;
	size_t len = strlen(text), done = 0;
	while (done < len) {
		ssize_t n = write(fd, text + done, len - done);
		if (n <= 0) {
			if (n < 0 && errno == EINTR)
				continue;
			break;
		}
		done += (size_t)n;
	}
	close(fd);
}

/* The first line of a file, without its newline; empty when it is absent. */
static void read_line(const char *path, char *out, size_t cap)
{
	FILE *f = fopen(path, "r");
	if (!f) {
		out[0] = 0;
		return;
	}
	if (!fgets(out, (int)cap, f))
		out[0] = 0;
	size_t len = strlen(out);
	if (len && out[len - 1] == '\n')
		out[len - 1] = 0;
	fclose(f);
}

static const char *value_of(const char *name, const char *fallback)
{
	const char *value = getenv(name);
	return value && *value ? value : fallback;
}

static const char *configfs_root(void)
{
	const char *env = getenv("PC_HID_CONFIGFS");
	if (env && *env)
		return env;
	if (is_dir("/config/usb_gadget"))
		return "/config/usb_gadget";
	if (is_dir("/sys/kernel/config/usb_gadget"))
		return "/sys/kernel/config/usb_gadget";
	return NULL;
}

static void make_paths(void)
{
	const char *root = configfs_root();
	if (!root)
		fail_text("no configfs usb_gadget: neither /config/usb_gadget nor"
			  " /sys/kernel/config/usb_gadget is mounted");
	snprintf(paths.configfs, sizeof paths.configfs, "%s", root);
	snprintf(paths.gadget_name, sizeof paths.gadget_name, "%s", value_of("PC_HID_GADGET", "pc_hid"));
	snprintf(paths.gadget, sizeof paths.gadget, "%s/%s", root, paths.gadget_name);
	snprintf(paths.udc_dir, sizeof paths.udc_dir, "%s", value_of("PC_HID_UDC_DIR", "/sys/class/udc"));
	snprintf(paths.hidg, sizeof paths.hidg, "%s", value_of("PC_HID_HIDG", "/dev/hidg0"));
	snprintf(paths.state, sizeof paths.state, "%s", value_of("PC_HID_STATE", "/data/vendor/pc-hid/state"));
}

static void write_in(const char *dir, const char *file, const char *value)
{
	char path[512];
	snprintf(path, sizeof path, "%s/%s", dir, file);
	write_file(path, value, 0);
}

/* ---- setup: the gadget tree, nothing bound -------------------------------- */

static void make_function(void)
{
	char function[500], path[560];
	snprintf(function, sizeof function, "%s/functions/hid.usb0", paths.gadget);
	mkdir_or_die(function);
	write_in(function, "subclass", "1"); /* boot */
	write_in(function, "protocol", "1"); /* keyboard */
	write_in(function, "report_length", "8");
	/* The bytes as they are, never a text form. */
	snprintf(path, sizeof path, "%s/report_desc", function);
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	if (fd < 0)
		fail("open report_desc", path);
	ssize_t n = write(fd, KEYBOARD_REPORT_DESC, sizeof KEYBOARD_REPORT_DESC);
	if (n < 0 || (size_t)n != sizeof KEYBOARD_REPORT_DESC) {
		close(fd);
		fail("write report_desc", path);
	}
	close(fd);
}

static void setup(void)
{
	mkdir_or_die(paths.gadget);
	write_in(paths.gadget, "bcdUSB", "0x0200");
	write_in(paths.gadget, "bDeviceClass", "0x00");
	write_in(paths.gadget, "bDeviceSubClass", "0x00");
	write_in(paths.gadget, "bDeviceProtocol", "0x00");
	write_in(paths.gadget, "idVendor", value_of("PC_HID_VID", "0x1209"));
	write_in(paths.gadget, "idProduct", value_of("PC_HID_PID", "0x0002"));
	char strings[560], config[520];
	snprintf(strings, sizeof strings, "%s/strings/0x409", paths.gadget);
	mkdir_or_die(strings);
	write_in(strings, "manufacturer", "pc-hid");
	write_in(strings, "product", "pc-hid gadget");
	snprintf(config, sizeof config, "%s/configs/c.1", paths.gadget);
	mkdir_or_die(config);
	snprintf(strings, sizeof strings, "%s/strings/0x409", config);
	mkdir_or_die(strings);
	write_in(strings, "configuration", "pc-hid");
	write_in(config, "MaxPower", "100");
	make_function();
	/* The link that puts the function in the configuration; the target is
	 * resolved from this process at the symlink call, so the full path. */
	char link[560], target[520];
	snprintf(link, sizeof link, "%s/configs/c.1/f1", paths.gadget);
	snprintf(target, sizeof target, "%s/functions/hid.usb0", paths.gadget);
	if (symlink(target, link) && errno != EEXIST)
		fail("link the function", link);
	printf("pc-hid: gadget ready at %s, nothing is bound\n", paths.gadget);
}

/* ---- enable: take the controller; disable: give it back -------------------- */

static void udc_name(char *out, size_t cap)
{
	const char *asked = getenv("PC_HID_UDC_NAME");
	if (asked && *asked) {
		snprintf(out, cap, "%s", asked);
		return;
	}
	DIR *d = opendir(paths.udc_dir);
	if (!d)
		fail("enumerate the controllers", paths.udc_dir);
	out[0] = 0;
	struct dirent *e;
	while ((e = readdir(d))) {
		if (e->d_name[0] == '.')
			continue;
		if (out[0]) {
			closedir(d);
			fail_text("several USB controllers exist: name the one to take with PC_HID_UDC_NAME");
		}
		snprintf(out, cap, "%s", e->d_name);
	}
	closedir(d);
	if (!out[0])
		fail_text("no USB controller exists under the controller directory");
}

static void free_gadget(const char *name)
{
	char udc[560];
	snprintf(udc, sizeof udc, "%s/%s/UDC", paths.configfs, name);
	write_if_present(udc, "");
}

static void enable(void)
{
	if (!is_dir(paths.gadget))
		fail_text("no gadget: run pc-hid setup first");
	/* Which gadget holds the controller now, to give it back at the stop. */
	char bound[280] = "-";
	DIR *d = opendir(paths.configfs);
	if (!d)
		fail("open configfs", paths.configfs);
	struct dirent *e;
	while ((e = readdir(d))) {
		if (e->d_name[0] == '.' || !strcmp(e->d_name, paths.gadget_name))
			continue;
		char path[560], current[64];
		snprintf(path, sizeof path, "%s/%s/UDC", paths.configfs, e->d_name);
		read_line(path, current, sizeof current);
		if (current[0]) {
			snprintf(bound, sizeof bound, "%s", e->d_name);
			break;
		}
	}
	closedir(d);
	char udc[280];
	udc_name(udc, sizeof udc);
	if (strcmp(bound, "-")) {
		free_gadget(bound);
		printf("pc-hid: %s freed to take %s\n", bound, udc);
	}
	char mine[520];
	snprintf(mine, sizeof mine, "%s/UDC", paths.gadget);
	write_file(mine, udc, 0);
	char state[600];
	snprintf(state, sizeof state, "udc=%s\ngadget=%s\n", udc, bound);
	write_file(paths.state, state, 1);
	printf("pc-hid: %s bound on %s (was %s)\n", paths.gadget, udc, bound);
}

static void disable(void)
{
	char state[600] = "";
	char udc[280] = "", previous[280] = "-";
	read_line(paths.state, state, sizeof state);
	char *line = state;
	while (line && *line) {
		char *end = strchr(line, '\n');
		if (end)
			*end = 0;
		if (!strncmp(line, STATE_UDC, strlen(STATE_UDC)))
			snprintf(udc, sizeof udc, "%s", line + strlen(STATE_UDC));
		if (!strncmp(line, STATE_GADGET, strlen(STATE_GADGET)))
			snprintf(previous, sizeof previous, "%s", line + strlen(STATE_GADGET));
		line = end ? end + 1 : NULL;
	}
	char mine[520];
	snprintf(mine, sizeof mine, "%s/UDC", paths.gadget);
	write_if_present(mine, "");
	if (strcmp(previous, "-") && strcmp(previous, paths.gadget_name)) {
		char dir[560];
		snprintf(dir, sizeof dir, "%s/%s/UDC", paths.configfs, previous);
		/* The ROM may have rebound its gadget on its own in the meantime;
		 * then its UDC file does not take the write: it owns the
		 * controller, and that is the wanted state. */
		if (exists(dir)) {
			write_if_present(dir, udc);
			printf("pc-hid: controller %s given back to %s\n", udc, previous);
		} else {
			printf("pc-hid: the gadget %s is gone; the controller %s stays free\n", previous, udc);
		}
	}
	unlink(paths.state);
}

/* ---- relay: the socket serves, the device file leaves ---------------------- */

static volatile sig_atomic_t stop_asked;

static void on_stop(int signal)
{
	(void)signal;
	stop_asked = 1;
}

static void relay(void)
{
	unsigned length = 8;
	char path[560], text[16];
	snprintf(path, sizeof path, "%s/functions/hid.usb0/report_length", paths.gadget);
	read_line(path, text, sizeof text);
	if (text[0]) {
		unsigned long got = strtoul(text, NULL, 10);
		if (got && got <= 64)
			length = (unsigned)got;
	}
	int dev = open(paths.hidg, O_WRONLY | O_CLOEXEC);
	if (dev < 0) {
		if (errno == ENOENT)
			fail_text("the HID device is missing: is the function created (pc-hid setup) and the controller bound (pc-hid enable)?");
		fail("open", paths.hidg);
	}
	const char *env = getenv("ANDROID_SOCKET_pc_hid");
	if (!env || !*env)
		fail_text("no socket of init: pc-hid relay runs as the init service (socket pc-hid)");
	int listener = (int)strtol(env, NULL, 10);
	if (listen(listener, 1))
		fail("listen", "the socket pc-hid");

	struct sigaction action = { 0 };
	action.sa_handler = on_stop;
	sigaction(SIGTERM, &action, NULL);
	sigaction(SIGINT, &action, NULL);

	struct pollfd watched = { listener, POLLIN, 0 };
	for (;;) {
		if (stop_asked) {
			close(dev);
			disable();
			return;
		}
		if (poll(&watched, 1, 2000) <= 0)
			continue;
		int client = accept(listener, NULL, NULL);
		if (client < 0) {
			if (errno == EINTR)
				continue;
			fail("accept", "the socket pc-hid");
		}
		/* One client at a time; the next one waits in the backlog. Its report
		 * buffer is declared inside the turn, so the partial bytes of a previous
		 * client never leak into this one. */
		unsigned char report[64], at = 0;
		struct pollfd from_client = { client, POLLIN, 0 };
		for (;;) {
			if (stop_asked)
				break;
			if (poll(&from_client, 1, 2000) <= 0)
				continue;
			ssize_t n = read(client, report + at, length - at);
			if (n <= 0) {
				if (n < 0 && errno == EINTR)
					continue;
				break; /* the client went away: the next one comes */
			}
			at += (unsigned)n;
			if (at == length) {
				unsigned done = 0;
				while (done < length) {
					ssize_t wrote = write(dev, report + done, length - done);
					if (wrote <= 0) {
						if (wrote < 0 && errno == EINTR)
							continue;
						fail("write", paths.hidg);
					}
					done += (unsigned)wrote;
				}
				at = 0;
			}
		}
		close(client);
		if (stop_asked) {
			close(dev);
			disable();
			return;
		}
	}
}

int main(int argc, char **argv)
{
	if (argc != 2)
		fail_text("usage: pc-hid setup|enable|disable|relay");
	make_paths();
	if (!strcmp(argv[1], "setup"))
		setup();
	else if (!strcmp(argv[1], "enable"))
		enable();
	else if (!strcmp(argv[1], "disable"))
		disable();
	else if (!strcmp(argv[1], "relay"))
		relay();
	else
		fail_text("usage: pc-hid setup|enable|disable|relay");
	return 0;
}
