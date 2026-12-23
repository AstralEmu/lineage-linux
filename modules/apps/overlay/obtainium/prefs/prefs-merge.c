/* SPDX-License-Identifier: MPL-2.0 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "prefs-merge.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAP_END "</map>"

/* True when xml already holds an entry named key. */
static int has_key(const char *xml, const char *key, size_t key_len)
{
    const char *p = xml;

    while ((p = strstr(p, "name=\"")) != NULL) {
        p += 6;
        if (strncmp(p, key, key_len) == 0 && p[key_len] == '"') {
            return 1;
        }
    }
    return 0;
}

int prefs_merge(const char *existing_xml, const char *template_xml, char **out)
{
    const char *existing = existing_xml != NULL ? existing_xml : "";
    const char *template_end, *existing_end;
    const char *p, *line_end;
    char *result = NULL;
    size_t size = 0;
    FILE *stream;

    if (out == NULL || template_xml == NULL) {
        return -1;
    }
    *out = NULL;
    template_end = strstr(template_xml, MAP_END);
    if (template_end == NULL) {
        return -1;
    }
    existing_end = strstr(existing, MAP_END);
    if (*existing != '\0' && existing_end == NULL) {
        return -1;
    }
    if (existing_end == NULL) {
        result = strdup(template_xml);
        if (result == NULL) {
            return -1;
        }
        *out = result;
        return 0;
    }

    stream = open_memstream(&result, &size);
    if (stream == NULL) {
        return -1;
    }
    fwrite(existing, 1, (size_t)(existing_end - existing), stream);
    for (p = template_xml; p < template_end; p = line_end + 1) {
        const char *name, *quote;

        line_end = memchr(p, '\n', (size_t)(template_end - p));
        if (line_end == NULL) {
            line_end = template_end;
        }
        name = strstr(p, "name=\"");
        if (name == NULL || name >= line_end) {
            continue;
        }
        name += 6;
        quote = memchr(name, '"', (size_t)(line_end - name));
        if (quote == NULL) {
            continue;
        }
        if (!has_key(existing, name, (size_t)(quote - name))) {
            fwrite(p, 1, (size_t)(line_end - p) + (line_end < template_end ? 1 : 0), stream);
        }
    }
    fputs(MAP_END, stream);
    fputs(existing_end + strlen(MAP_END), stream);
    if (fclose(stream) != 0) {
        free(result);
        return -1;
    }
    *out = result;
    return 0;
}
