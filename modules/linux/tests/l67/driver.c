/* Host driver of pam_pc_auth (the l67 suite): one pam_sm_authenticate call over a socket. */
#include <stdio.h>
#include <stdlib.h>
#include "security/pam_appl.h"
#include "security/pam_modules.h"

int pam_get_item(const pam_handle_t *pamh, int item_type, const void **item)
{
	(void)pamh;
	if (item_type == PAM_TTY) {
		const char *tty = getenv("L67_TTY");
		*item = tty ? tty : "unknown";
		return PAM_SUCCESS;
	}
	return PAM_AUTH_ERR;
}

int main(int argc, char **argv)
{
	if (argc > 3)
		return 2;
	return pam_sm_authenticate(NULL, 0, argc > 2 ? 1 : 0, (const char **)(argc > 2 ? &argv[2] : argv));
}
