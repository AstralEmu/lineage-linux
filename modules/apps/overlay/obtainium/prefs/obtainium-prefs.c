/* SPDX-License-Identifier: MPL-2.0
 *
 * Merges the app module's Obtainium defaults into the app's private
 * shared_prefs/FlutterSharedPreferences.xml, without waiting for the app to
 * run first.
 *
 * The file lives in app_data_file, which platform neverallows reserve to app
 * domains. This helper therefore:
 *   1. reads Obtainium's UID and data directory from packages.list,
 *   2. drops to that UID/GID (no DAC override capability),
 *   3. takes the data directory's SELinux context and sets it as the
 *      creation context, so the file carries the app's own MLS categories:
 *      without it the app's later SharedPreferences write would be denied
 *      by MLS,
 *   4. merges only the missing keys and renames a temporary file over the
 *      old one, so a failure never truncates the user's preferences.
 *
 * The build exempts the mlstrustedsubject class from the app-data neverallows
 * (modules/apps/overlay/sepolicy-neverallows.patch); modules/apps/README.md
 * records this as a security compromise.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "prefs-merge.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#if defined(OBTAINIUM_ANDROID)
#include <selinux/selinux.h>
#endif

#define PACKAGES_LIST "/data/system/packages.list"
#define PREFS_DIR "shared_prefs"
#define PREFS_FILE "FlutterSharedPreferences.xml"
#define PREFS_TMP PREFS_FILE ".obtainium"
#define PREFS_MODE 0660
#define PREFS_DIR_MODE 0771
#define WAIT_SECONDS 120

static void logmsg(const char *fmt, ...)
{
    va_list ap;

    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

/* The whole file, NUL-terminated, or NULL with errno set. */
static char *read_file(const char *path)
{
    struct stat st;
    char *buf;
    size_t size, done = 0;
    int fd;

    fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        return NULL;
    }
    if (fstat(fd, &st) != 0 || st.st_size < 0) {
        close(fd);
        errno = EIO;
        return NULL;
    }
    size = (size_t)st.st_size;
    buf = malloc(size + 1);
    if (buf == NULL) {
        close(fd);
        errno = ENOMEM;
        return NULL;
    }
    while (done < size) {
        ssize_t n = read(fd, buf + done, size - done);

        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            free(buf);
            close(fd);
            return NULL;
        }
        if (n == 0) {
            break;
        }
        done += (size_t)n;
    }
    close(fd);
    buf[done] = '\0';
    return buf;
}

/* 0 when found, 1 when not installed, -1 on a read error. */
static int find_app(const char *package, uid_t *uid, char **data_dir)
{
    char line[4096], name[256], dir[1024];
    FILE *list;
    int id;

    list = fopen(PACKAGES_LIST, "r");
    if (list == NULL) {
        return -1;
    }
    while (fgets(line, sizeof line, list) != NULL) {
        if (sscanf(line, "%255s %d %*s %1023s", name, &id, dir) == 3
            && strcmp(name, package) == 0) {
            fclose(list);
            *uid = (uid_t)id;
            *data_dir = strdup(dir);
            return *data_dir != NULL ? 0 : -1;
        }
    }
    fclose(list);
    return 1;
}

static int wait_dir(const char *path)
{
    struct stat st;
    int i;

    for (i = 0; i < WAIT_SECONDS; i++) {
        if (stat(path, &st) == 0 && S_ISDIR(st.st_mode)) {
            return 0;
        }
        sleep(1);
    }
    return -1;
}

static int join_path(char *dst, size_t size, const char *dir, const char *name)
{
    int n = snprintf(dst, size, "%s/%s", dir, name);

    return n < 0 || (size_t)n >= size ? -1 : 0;
}

static int write_all(int fd, const char *data, size_t size)
{
    size_t done = 0;

    while (done < size) {
        ssize_t n = write(fd, data + done, size - done);

        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        done += (size_t)n;
    }
    return 0;
}

int main(int argc, char **argv)
{
    const char *template_path, *package;
    char *template_xml = NULL, *existing = NULL, *merged = NULL, *data_dir = NULL;
    char prefs_dir[PATH_MAX], prefs[PATH_MAX], tmp[PATH_MAX];
    uid_t uid;
    int found, fd, rc = 1;

    if (argc != 3) {
        logmsg("usage: %s <template.xml> <package>", argv[0]);
        return 2;
    }
    template_path = argv[1];
    package = argv[2];

    template_xml = read_file(template_path);
    if (template_xml == NULL) {
        logmsg("cannot read the template %s: %s", template_path, strerror(errno));
        return 1;
    }
    found = find_app(package, &uid, &data_dir);
    if (found < 0) {
        logmsg("cannot read " PACKAGES_LIST ": %s", strerror(errno));
        goto out;
    }
    if (found > 0) {
        logmsg("%s is not installed: nothing to do", package);
        rc = 0;
        goto out;
    }
    /* Android gives every app its own primary group, equal to its UID. */
    if (setresgid(uid, uid, uid) != 0 || setresuid(uid, uid, uid) != 0) {
        logmsg("cannot drop to uid %u: %s", (unsigned)uid, strerror(errno));
        goto out;
    }
    if (wait_dir(data_dir) != 0) {
        logmsg("%s never appeared", data_dir);
        goto out;
    }
    if (join_path(prefs_dir, sizeof prefs_dir, data_dir, PREFS_DIR) != 0
        || join_path(prefs, sizeof prefs, prefs_dir, PREFS_FILE) != 0
        || join_path(tmp, sizeof tmp, prefs_dir, PREFS_TMP) != 0) {
        logmsg("the preferences path of %s is too long", data_dir);
        goto out;
    }

#if defined(OBTAINIUM_ANDROID)
    {
        char *context = NULL;

        if (getfilecon(data_dir, &context) < 0) {
            logmsg("cannot read the SELinux context of %s: %s", data_dir, strerror(errno));
            goto out;
        }
        if (setfscreatecon(context) < 0) {
            logmsg("cannot set the creation context of %s: %s", prefs, strerror(errno));
            freecon(context);
            goto out;
        }
        freecon(context);
    }
#else
    logmsg("refusing to write %s: built without libselinux", prefs);
    goto out;
#endif

    if (mkdir(prefs_dir, PREFS_DIR_MODE) != 0 && errno != EEXIST) {
        logmsg("cannot create %s: %s", prefs_dir, strerror(errno));
        goto out;
    }
    errno = 0;
    existing = read_file(prefs);
    if (existing == NULL && errno != ENOENT) {
        logmsg("cannot read %s: %s", prefs, strerror(errno));
        goto out;
    }
    if (prefs_merge(existing, template_xml, &merged) != 0) {
        logmsg("%s is malformed: refusing to overwrite it", prefs);
        goto out;
    }
    if (existing != NULL && strcmp(merged, existing) == 0) {
        logmsg("all the defaults are already in %s", prefs);
        rc = 0;
        goto out;
    }
    fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, PREFS_MODE);
    if (fd < 0) {
        logmsg("cannot create %s: %s", tmp, strerror(errno));
        goto out;
    }
    if (fchmod(fd, PREFS_MODE) != 0 || write_all(fd, merged, strlen(merged)) != 0
        || fsync(fd) != 0 || close(fd) != 0) {
        logmsg("cannot write %s: %s", tmp, strerror(errno));
        close(fd);
        unlink(tmp);
        goto out;
    }
    if (rename(tmp, prefs) != 0) {
        logmsg("cannot replace %s: %s", prefs, strerror(errno));
        unlink(tmp);
        goto out;
    }
    logmsg("merged the Obtainium defaults into %s", prefs);
    rc = 0;

out:
    free(merged);
    free(existing);
    free(data_dir);
    free(template_xml);
    return rc;
}
