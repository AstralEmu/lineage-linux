// SPDX-License-Identifier: Apache-2.0
// L73: Qt and KDE apps read Android's palette from kdeglobals, which only the "kde" platform theme
// (plasma-integration) loads. Linked with pc-containerd's own sources at the pinned PcTerminal.
#include "check.h"
#include "basepkgs.h"
#include "runtime.h"

#include <string.h>

static const char *var_of(const struct exec_env *e, const char *name)
{
	size_t n = strlen(name);
	for (int i = 0; i < e->count; i++)
		if (!strncmp(e->vars[i], name, n) && e->vars[i][n] == '=')
			return e->vars[i] + n + 1;
	return NULL;
}

/* nominal: a container's programs get the kde Qt platform theme */
static void qt_reads_the_kde_platform_theme(void)
{
	struct exec_env e;
	struct env_input in = { .user = "user", .uid = 1000, .home = "/home/user", .shell = "/bin/sh" };
	CHECK(!build_exec_env(&e, &in, NULL, NULL, 0));
	const char *theme = var_of(&e, "QT_QPA_PLATFORMTHEME");
	CHECK(theme != NULL);
	CHECK(theme && !strcmp(theme, "kde"));
}

/* edge: the request's own value still wins */
static void the_request_can_choose_another_theme(void)
{
	struct exec_env e;
	struct env_input in = { .user = "user", .uid = 1000, .home = "/home/user", .shell = "/bin/sh" };
	const char *keys[] = { "QT_QPA_PLATFORMTHEME" }, *values[] = { "qt6ct" };
	CHECK(!build_exec_env(&e, &in, keys, values, 1));
	const char *theme = var_of(&e, "QT_QPA_PLATFORMTHEME");
	CHECK(theme && !strcmp(theme, "qt6ct"));
}

/* nominal: the distros whose package name is known install plasma-integration; it is optional (never fails the install) */
static void profiles_install_plasma_integration(void)
{
	static const char *const distros[] = { "postmarketos", "alpine", "archlinux", "cachyos" };
	for (size_t i = 0; i < sizeof distros / sizeof *distros; i++) {
		char script[8192];
		const struct base_profile *p = find_base_profile(distros[i]);
		CHECK(p != NULL);
		CHECK(p && !build_base_script(p, 1, script, sizeof script));
		const char *at = strstr(script, "plasma-integration");
		CHECK(at != NULL);
		/* only the optional list: the line that fails the install ("|| exit 1") must not carry it */
		const char *exit_line = strstr(script, "|| exit 1\n");
		CHECK(!at || !exit_line || at > exit_line);
	}
}

/* error: a distro without a table still has no profile (nothing invented for it) */
static void unknown_distro_stays_without_profile(void)
{
	CHECK(find_base_profile("not-a-distro") == NULL);
}

int main(void)
{
	RUN(qt_reads_the_kde_platform_theme);
	RUN(the_request_can_choose_another_theme);
	RUN(profiles_install_plasma_integration);
	RUN(unknown_distro_stays_without_profile);
	return CHECK_DONE();
}
