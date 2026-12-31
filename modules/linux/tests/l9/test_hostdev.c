/* SPDX-License-Identifier: Apache-2.0
 * L9: the gamepad the person plugs in reaches a running container.
 *
 * Builds against the pinned pc-containerd sources (containerd/src/hostdev.c) and drives them with a
 * fake machine: a sysfs with two input devices (a gamepad and a keyboard), the host's /dev with the
 * event nodes' key bitmaps as their content, the container's mount table and a recorder in place of
 * the daemon's node sync. The six helpers the module borrows from the rest of the daemon
 * (read_text_file, probe_event_key_bits, find_mount_point, read_guest_mountinfo, lock_nodes,
 * is_node_gone) are stubbed below; the module's own logic is the code under test. The probe stub
 * reads the fake node's bytes: a container holds no real evdev to answer EVIOCGBIT.
 *
 *   cc -std=gnu11 -Wall -Wextra -Werror -Icontainerd/src -o test_hostdev \
 *       test_hostdev.c containerd/src/hostdev.c hostdev_stubs.c
 *
 * Prints one "ok <id> <what>" line per check; a failure prints "FAIL <id> <what>: <reason>" and the
 * program exits 1.
 */
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "hostdev.h"
#include "media.h"
#include "nodes.h"
#include "sysops.h"
#include "util.h"

static int failures;

static void ok(const char *id, const char *what) { printf("ok %s %s\n", id, what); }

static void fail(const char *id, const char *what, const char *why)
{
	printf("FAIL %s %s: %s\n", id, what, why);
	failures++;
}

/* ---- the fake machine ------------------------------------------------------------------- */

static char root[96]; /* the fake machine sits in a short /tmp path */
static const char *guest_mountinfo = "";
static const int init_pid = 4242;

#define RECORDED_MAX 64
static struct {
	int attaches, detaches;
	char attach[RECORDED_MAX][NODE_PATH_MAX];
	char detach[RECORDED_MAX][NODE_PATH_MAX];
	int calls;
} recorded;

static void reset_records(void) { memset(&recorded, 0, sizeof recorded); }

static int fake_sync_nodes(const struct sys_env *env, const struct media_spec *spec, const struct node_spec *attach,
			   int attach_count, const char *const *detach, int detach_count)
{
	(void)env;
	(void)spec;
	recorded.calls++;
	for (int i = 0; i < attach_count && recorded.attaches < RECORDED_MAX; i++)
		snprintf(recorded.attach[recorded.attaches++], NODE_PATH_MAX, "%s", attach[i].target);
	for (int i = 0; i < detach_count && recorded.detaches < RECORDED_MAX; i++)
		snprintf(recorded.detach[recorded.detaches++], NODE_PATH_MAX, "%s", detach[i]);
	return 0;
}

static const struct sys_ops fake_ops = { .sync_nodes = fake_sync_nodes };

static int recorded_attach(const char *path)
{
	for (int i = 0; i < recorded.attaches; i++)
		if (!strcmp(recorded.attach[i], path))
			return 1;
	return 0;
}

static int recorded_detach(const char *path)
{
	for (int i = 0; i < recorded.detaches; i++)
		if (!strcmp(recorded.detach[i], path))
			return 1;
	return 0;
}

/* The stubs of the helpers hostdev.c borrows. */

int save_text_file(const char *path, const char *text, unsigned mode)
{
	(void)path;
	(void)text;
	(void)mode;
	return -1; /* the switches are read, never saved, by these checks */
}

int read_text_file(const char *path, char *out, size_t cap)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	ssize_t n = read(fd, out, cap - 1);
	close(fd);
	if (n < 0 || (size_t)n >= cap - 1)
		return -1;
	out[n] = 0;
	return 0;
}

/* The container test holds no real evdev: the probe reads the fake node's bytes, the bitmap the
 * fake machine wrote as the event node's content. */
int probe_event_key_bits(const char *source, unsigned char *bits, size_t cap)
{
	int fd = open(source, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	ssize_t n = read(fd, bits, cap);
	close(fd);
	return n >= 0 ? (int)n : -1;
}

const char *find_mount_point(const char *line, const char **end)
{
	const char *p = line;
	for (int field = 1; field < 5; field++) {
		p += strcspn(p, " \n");
		if (*p != ' ')
			return NULL;
		p++;
	}
	*end = p + strcspn(p, " \n");
	return p;
}

int read_guest_mountinfo(const struct sys_env *env, int pid, char *out, size_t cap)
{
	(void)env;
	if (pid != init_pid)
		return -1;
	snprintf(out, cap, "%s", guest_mountinfo);
	return 0;
}

int lock_nodes(const struct sys_env *env)
{
	(void)env;
	return 0;
}

int is_node_gone(const struct sys_env *env, int pid, const char *path)
{
	(void)env;
	(void)pid;
	(void)path;
	return 0;
}

/* ---- the fake file system ---------------------------------------------------------------- */

static void make_dir(const char *path)
{
	char cmd[PATH_MAX + 32];
	snprintf(cmd, sizeof cmd, "mkdir -p '%s'", path);
	if (system(cmd))
		fprintf(stderr, "mkdir %s failed\n", path), exit(2);
}

static void write_file(const char *path, const char *text)
{
	FILE *f = fopen(path, "w");
	if (!f) {
		fprintf(stderr, "cannot write %s\n", path);
		exit(2);
	}
	fputs(text, f);
	fclose(f);
}

/* The EVIOCGBIT(EV_KEY) bitmap bytes for the given key bits: byte i/8, bit i%8, the layout the
 * kernel hands out on the little-endian ABIs the daemon builds for. */
#define KEYBITS 96
static void build_key_bitmap(unsigned char *bits, size_t cap, const unsigned *list, int count)
{
	memset(bits, 0, cap);
	for (int i = 0; i < count; i++) {
		if (list[i] / 8u >= cap) {
			fprintf(stderr, "key bit past the bitmap\n");
			exit(2);
		}
		bits[list[i] / 8u] |= (unsigned char)(1u << (list[i] % 8u));
	}
}

/* One input device under the fake sysfs, with its key bitmap (the content of its fake event and
 * joystick nodes) and the nodes it has in the fake /dev. */
static void add_input_device(int index, const unsigned char *keybits, const char *const *nodes, int node_count)
{
	char dir[160], path[256];
	snprintf(dir, sizeof dir, "%s/sys/class/input/input%d", root, index);
	make_dir(dir);
	snprintf(path, sizeof path, "%s/dev/input", root);
	make_dir(path);
	for (int i = 0; i < node_count; i++) {
		/* sysfs shows the event and joystick devices as folders below their input device. */
		snprintf(path, sizeof path, "%s/%s", dir, nodes[i]);
		make_dir(path);
		snprintf(path, sizeof path, "%s/dev/input/%s", root, nodes[i]);
		FILE *f = fopen(path, "wb");
		if (!f) {
			fprintf(stderr, "cannot write %s\n", path);
			exit(2);
		}
		fwrite(keybits, 1, KEYBITS, f);
		fclose(f);
	}
}

static void set_mountinfo(const char *text) { guest_mountinfo = text; }

/* ---- the checks ------------------------------------------------------------------------- */

static void a_gamepad_is_its_buttons(void)
{
	unsigned pad[] = { 0x130, 0x133 }; /* BTN_SOUTH, BTN_NORTH */
	unsigned keyboard[] = { 1, 2, 30 }; /* KEY_ESC, KEY_1, KEY_A */
	unsigned char bits[KEYBITS];
	build_key_bitmap(bits, sizeof bits, pad, 2);
	if (!is_gamepad_keys(bits, sizeof bits))
		return fail("G1", "a controller is recognised by its buttons", "BTN_SOUTH and BTN_NORTH were not seen");
	build_key_bitmap(bits, sizeof bits, keyboard, 3);
	if (is_gamepad_keys(bits, sizeof bits))
		return fail("G1", "a controller is recognised by its buttons", "a keyboard was taken for a controller");
	if (is_gamepad_keys(bits, 0))
		return fail("G1", "a controller is recognised by its buttons", "an empty bitmap was taken for a controller");
	ok("G1", "a controller is recognised by its buttons");
}

static void bitmap_bits_are_read_from_the_right(void)
{
	unsigned bit[] = { 304 }; /* BTN_SOUTH */
	unsigned char bits[KEYBITS];
	build_key_bitmap(bits, sizeof bits, bit, 1);
	if (!has_key_bit(bits, sizeof bits, 304))
		return fail("G2", "the button bitmap bits are read from the right", "BTN_SOUTH is missing in its own bitmap");
	if (has_key_bit(bits, sizeof bits, 0) || has_key_bit(bits, sizeof bits, 200))
		return fail("G2", "the button bitmap bits are read from the right", "a bit that was not set was read as set");
	if (has_key_bit(bits, 38, 304))
		return fail("G2", "the button bitmap bits are read from the right", "a bit past the answered length was read as set");
	ok("G2", "the button bitmap bits are read from the right");
}

static void only_device_nodes_are_taken(void)
{
	const char *yes[] = { "/dev/input/event3", "/dev/input/js0", "/dev/kvm" };
	const char *no[] = { "/dev/input/mouse0", "/dev/input/event", "/dev/input/by-id/usb-pad-event",
			     "/dev/dri/card0", "/dev/sda1", "/dev/kvm2" };
	for (size_t i = 0; i < sizeof yes / sizeof *yes; i++)
		if (!is_host_node(yes[i]))
			return fail("G3", "only input and KVM device nodes are candidates", yes[i]);
	for (size_t i = 0; i < sizeof no / sizeof *no; i++)
		if (is_host_node(no[i]))
			return fail("G3", "only input and KVM device nodes are candidates", no[i]);
	ok("G3", "only input and KVM device nodes are candidates");
}

static void a_controller_comes_with_its_event_and_js_nodes(void)
{
	struct sys_env env = { .dev = NULL, .sys = NULL };
	char dev[128], sys[128];
	snprintf(dev, sizeof dev, "%s/dev", root);
	snprintf(sys, sizeof sys, "%s/sys", root);
	env.dev = dev;
	env.sys = sys;
	const char *pad_nodes[] = { "event3", "js0" };
	const char *keyboard_nodes[] = { "event4" };
	unsigned char padbits[KEYBITS], keybits[KEYBITS];
	unsigned pad[] = { 0x130 };
	unsigned keyboard[] = { 30 };
	build_key_bitmap(padbits, sizeof padbits, pad, 1);
	add_input_device(3, padbits, pad_nodes, 2);
	build_key_bitmap(keybits, sizeof keybits, keyboard, 1);
	add_input_device(4, keybits, keyboard_nodes, 1);
	struct node_set nodes;
	int count = list_gamepad_nodes(&env, &nodes);
	if (count != 2)
		return fail("G4", "a controller contributes its event and joystick nodes",
			    "the controller and its two nodes did not give exactly two nodes");
	for (int i = 0; i < nodes.count; i++)
		if (strcmp(nodes.paths[i], "/dev/input/event3") && strcmp(nodes.paths[i], "/dev/input/js0"))
			return fail("G4", "a controller contributes its event and joystick nodes", nodes.paths[i]);
	ok("G4", "a controller contributes its event and joystick nodes");
}

static void a_running_container_receives_them(void)
{
	struct sys_env env = { .dev = NULL, .sys = NULL, .is_rootless = 0 };
	char dev[128], sys[128];
	snprintf(dev, sizeof dev, "%s/dev", root);
	snprintf(sys, sizeof sys, "%s/sys", root);
	env.dev = dev;
	env.sys = sys;
	struct pc_features features;
	init_features(&features);
	set_mountinfo("");
	reset_records();
	sync_host_devices(&env, &fake_ops, init_pid, 2000000000u, &features);
	if (!recorded_attach("/dev/input/event3") || !recorded_attach("/dev/input/js0"))
		return fail("G5", "a running container is given the controller's nodes",
			    "the attach plan lacks /dev/input/event3 or /dev/input/js0");
	if (recorded_attach("/dev/input/event4"))
		return fail("G5", "a running container is given the controller's nodes", "a keyboard node was attached");
	ok("G5", "a running container is given the controller's nodes");
}

static void the_switch_takes_them_away(void)
{
	struct sys_env env = { .dev = NULL, .sys = NULL };
	char dev[128], sys[128];
	snprintf(dev, sizeof dev, "%s/dev", root);
	snprintf(sys, sizeof sys, "%s/sys", root);
	env.dev = dev;
	env.sys = sys;
	struct pc_features features;
	init_features(&features);
	features.gamepads = 0;
	/* The container already holds the controller's nodes: they are detached, none is attached. */
	set_mountinfo("36 35 0:33 / /dev/input/event3 rw,nosuid - devtmpfs devtmpfs rw\n"
		      "37 35 0:34 / /dev/input/js0 rw,nosuid - devtmpfs devtmpfs rw\n");
	reset_records();
	sync_host_devices(&env, &fake_ops, init_pid, 2000000000u, &features);
	if (recorded.attaches)
		return fail("G6", "turning the switch off takes the nodes away", "a node was attached with the switch off");
	if (!recorded_detach("/dev/input/event3") || !recorded_detach("/dev/input/js0"))
		return fail("G6", "turning the switch off takes the nodes away", "the held nodes were not detached");
	ok("G6", "turning the switch off takes the nodes away");
}

static void kvm_follows_its_switch(void)
{
	struct sys_env env = { .dev = NULL, .sys = NULL };
	char dev[128], sys[128], kvm[192];
	snprintf(dev, sizeof dev, "%s/dev", root);
	snprintf(sys, sizeof sys, "%s/sys", root);
	env.dev = dev;
	env.sys = sys;
	snprintf(kvm, sizeof kvm, "%s/kvm", dev);
	write_file(kvm, "");
	struct pc_features features;
	init_features(&features);
	set_mountinfo("");
	reset_records();
	sync_host_devices(&env, &fake_ops, init_pid, 2000000000u, &features);
	if (!recorded_attach("/dev/kvm"))
		return fail("G7", "/dev/kvm follows its switch", "the host has /dev/kvm and it was not attached");
	features.kvm = 0;
	reset_records();
	sync_host_devices(&env, &fake_ops, init_pid, 2000000000u, &features);
	if (recorded_attach("/dev/kvm"))
		return fail("G7", "/dev/kvm follows its switch", "it was attached with its switch off");
	ok("G7", "/dev/kvm follows its switch");
}

static void only_this_modules_nodes_are_read_back(void)
{
	struct node_set held;
	read_host_node_mounts("25 30 0:22 / /proc rw,nosuid - proc proc rw\n"
			      "36 35 0:33 / /dev/input/event3 rw,nosuid - devtmpfs devtmpfs rw\n"
			      "37 35 0:34 / /dev/kvm rw,nosuid - devtmpfs devtmpfs rw\n"
			      "38 35 0:35 / /media/usb rw,nosuid - vfat vfat rw\n"
			      "39 35 0:36 / /dev/bus/usb/001/002 rw,nosuid - devtmpfs devtmpfs rw\n", &held);
	if (held.count != 2)
		return fail("G8", "the container's held nodes are read back", "more than the controller and KVM were read");
	for (int i = 0; i < held.count; i++)
		if (strcmp(held.paths[i], "/dev/input/event3") && strcmp(held.paths[i], "/dev/kvm"))
			return fail("G8", "the container's held nodes are read back", held.paths[i]);
	ok("G8", "the container's held nodes are read back");
}

int main(void)
{
	char pattern[] = "/tmp/l9-hostdev-XXXXXX";
	if (!mkdtemp(pattern)) {
		perror("mkdtemp");
		return 2;
	}
	snprintf(root, sizeof root, "%s", pattern);

	a_gamepad_is_its_buttons();
	bitmap_bits_are_read_from_the_right();
	only_device_nodes_are_taken();
	a_controller_comes_with_its_event_and_js_nodes();
	a_running_container_receives_them();
	the_switch_takes_them_away();
	kvm_follows_its_switch();
	only_this_modules_nodes_are_read_back();

	char cmd[PATH_MAX + 16];
	snprintf(cmd, sizeof cmd, "rm -rf '%s'", root);
	if (system(cmd))
		fprintf(stderr, "cleanup failed\n");
	if (failures) {
		printf("%d check(s) failed\n", failures);
		return 1;
	}
	printf("hostdev: %d checks, 0 failed\n", 8);
	return 0;
}
