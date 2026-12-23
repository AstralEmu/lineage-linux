/* SPDX-License-Identifier: MPL-2.0
 *
 * Host-only declarations of the libselinux calls the prefs helper makes. The
 * device build gets the real header from libselinux; this stub lets a host
 * test compile the device code path without the libselinux development
 * files.
 */
#ifndef OBTAINIUM_TEST_SELINUX_H
#define OBTAINIUM_TEST_SELINUX_H

int getfilecon(const char *path, char **con);
int setfscreatecon(const char *con);
void freecon(char *con);

#endif

