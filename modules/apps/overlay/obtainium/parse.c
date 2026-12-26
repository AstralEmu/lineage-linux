/* SPDX-License-Identifier: MPL-2.0
 *
 * Reads an Obtainium export JSON. Slices it into one <id>.json per app
 * entry, the layout of Obtainium's app_data, into the staging directory;
 * nothing of the list directory is touched here: the store service owns the
 * merge, so a malformed or unsafe candidate never reaches it.
 *
 * A valid list is a UTF-8 JSON document holding either
 *   {"apps": [ app, ... ], ...}
 * (the export format of the obtainium emulation packs) or [ app, ... ],
 * where every app is an object carrying at least a string "id" and a string
 * "url". An entry is copied verbatim, byte for byte: Obtainium re-reads its
 * own files, so keys the store does not know survive.
 *
 * Get mode (`--get <file> <key>`) prints the string value of a top-level
 * key with the standard JSON escapes decoded. The store service uses it to
 * tell a user edit apart from Obtainium's own refresh of an entry.
 *
 * Refused: an input larger than MAX_LIST_BYTES, a non-JSON document, an entry
 * without a safe id or without its url, an id that uses a JSON escape or
 * appears twice in one list, and lists with more than MAX_ENTRIES entries.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAX_LIST_BYTES (16u * 1024u * 1024u)
#define MAX_ENTRIES 16384u
#define MAX_ID 128u

typedef struct {
    const char *buf;
    size_t size;
    size_t at;
} Json;

static int fail(const char *what)
{
    fprintf(stderr, "obtainium-parse: %s\n", what);
    return 1;
}

static void skip_ws(Json *j)
{
    while (j->at < j->size) {
        char c = j->buf[j->at];
        if (c != ' ' && c != '\t' && c != '\n' && c != '\r')
            break;
        j->at++;
    }
}

/* The raw range of one JSON string, quotes included. An escape is refused
 * unless the caller allows them: ids are plain safe words. */
static int parse_string(Json *j, size_t *start, size_t *end, int escapes)
{
    size_t i;

    skip_ws(j);
    i = j->at;
    if (i >= j->size || j->buf[i] != '"')
        return -1;
    *start = i;
    i++;
    while (i < j->size) {
        char c = j->buf[i];
        if (c == '"') {
            j->at = i + 1;
            *end = j->at;
            return 0;
        }
        if (c == '\\') {
            if (!escapes || i + 1 >= j->size)
                return -1;
            i += 2;
            continue;
        }
        i++;
    }
    return -1;
}

/* Validates and skips any value: strings, literals, arrays, objects. The
 * entries are copied verbatim and Obtainium reads their fields, so unknown
 * content is only validated structurally. */
static int skip_value(Json *j)
{
    skip_ws(j);
    if (j->at >= j->size)
        return -1;
    if (j->buf[j->at] == '"') {
        size_t s, e;
        return parse_string(j, &s, &e, 1);
    }
    if (j->buf[j->at] == '{' || j->buf[j->at] == '[') {
        char open = j->buf[j->at], close = open == '{' ? '}' : ']';
        int expect_value = 1;

        j->at++;
        while (j->at < j->size) {
            char c;
            skip_ws(j);
            if (j->at >= j->size)
                return -1;
            c = j->buf[j->at];
            if (c == close) {
                if (expect_value)
                    return -1;
                j->at++;
                return 0;
            }
            if (c == ',') {
                if (expect_value)
                    return -1;
                expect_value = 1;
                j->at++;
                continue;
            }
            if (open == '{') {
                size_t ks, ke;
                if (!expect_value)
                    return -1;
                if (parse_string(j, &ks, &ke, 1) != 0)
                    return -1;
                skip_ws(j);
                if (j->at >= j->size || j->buf[j->at] != ':')
                    return -1;
                j->at++;
                if (skip_value(j) != 0)
                    return -1;
                expect_value = 0;
                continue;
            }
            if (skip_value(j) != 0)
                return -1;
            expect_value = 0;
        }
        return -1;
    }
    {
        size_t i = j->at;
        while (i < j->size) {
            char c = j->buf[i];
            if (c == ',' || c == '}' || c == ']' || c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '"')
                break;
            i++;
        }
        if (i == j->at)
            return -1;
        j->at = i;
        return 0;
    }
}

/* The range of the value that key holds at the entry's own level, first
 * occurrence, inside [start,end). */
static int entry_field(const char *buf, size_t start, size_t end,
                       const char *key, size_t *vstart, size_t *vend)
{
    Json j = { buf, end, start };
    size_t ks, ke, len = strlen(key);

    skip_ws(&j);
    if (j.at >= j.size || buf[j.at] != '{')
        return -1;
    j.at++;
    while (1) {
        skip_ws(&j);
        if (j.at >= j.size)
            return -1;
        if (buf[j.at] == '}')
            return -1;
        if (buf[j.at] == ',') { j.at++; continue; }
        if (parse_string(&j, &ks, &ke, 1) != 0)
            return -1;
        skip_ws(&j);
        if (j.at >= j.size || buf[j.at] != ':')
            return -1;
        j.at++;
        skip_ws(&j);
        if (j.at >= j.size)
            return -1;
        *vstart = j.at;
        if (skip_value(&j) != 0)
            return -1;
        *vend = j.at;
        /* ke-ks counts the two quotes in the raw key. */
        if (ke - ks - 2 == len && memcmp(buf + ks + 1, key, len) == 0)
            return 0;
    }
}

/* The decoded text of one string range, escapes and \uXXXX included, or
 * NULL. */
static char *decode_string(const char *buf, size_t start, size_t end)
{
    char *out = malloc(end - start);
    size_t i = start + 1, o = 0;

    if (out == NULL)
        return NULL;
    while (i + 1 < end) {
        char c = buf[i];
        if (c != '\\') {
            out[o++] = c;
            i++;
            continue;
        }
        i++;
        switch (buf[i]) {
        case '"': case '\\': case '/':
            out[o++] = buf[i];
            i++;
            break;
        case 'b': out[o++] = '\b'; i++; break;
        case 'f': out[o++] = '\f'; i++; break;
        case 'n': out[o++] = '\n'; i++; break;
        case 'r': out[o++] = '\r'; i++; break;
        case 't': out[o++] = '\t'; i++; break;
        case 'u': {
            unsigned long point = 0;
            int k;
            for (k = 0; k < 4; k++) {
                char h = buf[++i];
                point <<= 4;
                if (h >= '0' && h <= '9') point |= (unsigned long)(h - '0');
                else if (h >= 'a' && h <= 'f') point |= (unsigned long)(h - 'a' + 10);
                else if (h >= 'A' && h <= 'F') point |= (unsigned long)(h - 'A' + 10);
                else { free(out); return NULL; }
            }
            i++;
            if (point < 0x80) out[o++] = (char)point;
            else if (point < 0x800) {
                out[o++] = (char)(0xc0 | (point >> 6));
                out[o++] = (char)(0x80 | (point & 0x3f));
            } else if (point < 0x10000 && !(point >= 0xd800 && point <= 0xdfff)) {
                out[o++] = (char)(0xe0 | (point >> 12));
                out[o++] = (char)(0x80 | ((point >> 6) & 0x3f));
                out[o++] = (char)(0x80 | (point & 0x3f));
            } else {
                free(out);
                return NULL;
            }
            break;
        }
        default:
            free(out);
            return NULL;
        }
    }
    out[o] = '\0';
    return out;
}

/* The file bytes, NUL-terminated, or NULL with errno set. */
static char *read_file(const char *path)
{
    struct stat st;
    char *buf;
    size_t size, done = 0;
    FILE *fh;

    if (stat(path, &st) != 0 || !S_ISREG(st.st_mode))
        return NULL;
    if (st.st_size < 0 || (unsigned long long)st.st_size > MAX_LIST_BYTES) {
        errno = EFBIG;
        return NULL;
    }
    size = (size_t)st.st_size;
    buf = malloc(size + 1);
    if (buf == NULL)
        return NULL;
    fh = fopen(path, "rb");
    if (fh == NULL) {
        free(buf);
        return NULL;
    }
    while (done < size) {
        size_t n = fread(buf + done, 1, size - done, fh);

        if (n == 0) {
            if (ferror(fh)) {
                fclose(fh);
                free(buf);
                errno = EIO;
                return NULL;
            }
            break;
        }
        done += n;
    }
    fclose(fh);
    buf[done] = '\0';
    return buf;
}

/* A safe id: a package-like word, safe as a file name and as a makefile
 * word, with no escape in it. */
static int id_safe(const char *id)
{
    size_t i;

    if (id[0] == '\0' || strlen(id) > MAX_ID)
        return 0;
    if (!(id[0] >= 'A' && id[0] <= 'Z') && !(id[0] >= 'a' && id[0] <= 'z')
        && id[0] != '_')
        return 0;
    for (i = 1; id[i] != '\0'; i++) {
        char c = id[i];
        int ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')
            || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-';
        if (!ok)
            return 0;
    }
    return 1;
}

/* One entry of a list: validated, de-duplicated against the ids already
 * staged, then copied verbatim into stage/<id>.json. */
static int stage_entry(const char *buf, size_t estart, size_t eend,
                       const char *stage, char **ids, size_t count, size_t *added)
{
    size_t id_start, id_end, url_start, url_end;
    char *id, *url;
    char path[256];
    FILE *out;

    if (entry_field(buf, estart, eend, "id", &id_start, &id_end) != 0
        || entry_field(buf, estart, eend, "url", &url_start, &url_end) != 0)
        return fail("an entry carries no id or no url");
    if (memchr(buf + id_start, '\\', id_end - id_start) != NULL)
        return fail("an id carries a JSON escape");
    id = decode_string(buf, id_start, id_end);
    url = decode_string(buf, url_start, url_end);
    if (id == NULL || url == NULL || !id_safe(id))
        return fail("an entry carries an unsafe id or url");
    (void)url;
    free(url);
    {
        size_t low = 0, high = count;
        while (low < high) {
            size_t mid = low + (high - low) / 2;
            if (strcmp(ids[mid], id) < 0) low = mid + 1; else high = mid;
        }
        if (low < count && strcmp(ids[low], id) == 0) {
            fail("an id is given twice in one list");
            free(id);
            return 1;
        }
        if (*added >= MAX_ENTRIES) {
            fail("the list holds more entries than the cap");
            free(id);
            return 1;
        }
        memmove(ids + low + 1, ids + low, (count - low) * sizeof *ids);
        ids[low] = id;
        (*added)++;
    }
    if (snprintf(path, sizeof path, "%s/%s.json", stage, id) >= (int)sizeof path || strchr(id, '/') != NULL)
        return fail("an id does not fit a stage path");
    out = fopen(path, "wb");
    if (out == NULL)
        return fail("cannot stage an entry");
    if (fwrite(buf + estart, 1, eend - estart, out) != eend - estart || fclose(out) != 0 || chmod(path, 0660) != 0)
        return fail("cannot stage an entry");
    return 0;
}

/* The apps of one export: {"apps": [...]} or a bare [...]. */
static int slice(const char *path, const char *stage)
{
    char *buf = read_file(path);
    Json j;
    char **ids = calloc((size_t)MAX_ENTRIES, sizeof *ids);
    size_t added = 0;
    int rc = 0, items = 0;
    size_t estart, eend;

    if (ids == NULL)
        return fail("cannot stage the list");
    if (buf == NULL)
        return fail("cannot read the list");
    j.buf = buf;
    j.size = strlen(buf);
    j.at = 0;
    skip_ws(&j);
    if (j.at < j.size && j.buf[j.at] == '{') {
        int has = 0;
        j.at++;
        while (1) {
            size_t ks, ke, vs;
            skip_ws(&j);
            if (j.at >= j.size)
                return fail("not a valid JSON document");
            if (j.buf[j.at] == '}')
                break;
            if (j.buf[j.at] == ',') { j.at++; continue; }
            if (parse_string(&j, &ks, &ke, 1) != 0)
                return fail("not a valid JSON document");
            skip_ws(&j);
            if (j.at >= j.size || j.buf[j.at] != ':')
                return fail("not a valid JSON document");
            j.at++;
            skip_ws(&j);
            vs = j.at;
            if (skip_value(&j) != 0)
                return fail("not a valid JSON document");
            if (ke - ks == 6 && memcmp(buf + ks + 1, "apps", 4) == 0) {
                has = 1;
                j.at = vs;
                skip_ws(&j);
                if (j.at >= j.size || j.buf[j.at] != '[')
                    return fail("apps is not a list");
                j.at++;
                while (1) {
                    skip_ws(&j);
                    if (j.at >= j.size)
                        return fail("not a valid JSON document");
                    if (j.buf[j.at] == ']') {
                        j.at++;
                        break;
                    }
                    if (j.buf[j.at] == ',') { j.at++; continue; }
                    estart = j.at;
                    if (skip_value(&j) != 0)
                        return fail("an entry is not valid JSON");
                    eend = j.at;
                    if (buf[estart] != '{')
                        return fail("an entry is not an object");
                    items++;
                    rc = stage_entry(buf, estart, eend, stage, ids, added, &added);
                    if (rc != 0)
                        return rc;
                }
            }
        }
        if (!has)
            return fail("the document carries no apps list");
    } else if (j.at < j.size && j.buf[j.at] == '[') {
        j.at++;
        while (1) {
            skip_ws(&j);
            if (j.at >= j.size)
                return fail("not a valid JSON document");
            if (j.buf[j.at] == ']') { j.at++; break; }
            if (j.buf[j.at] == ',') { j.at++; continue; }
            estart = j.at;
            if (skip_value(&j) != 0)
                return fail("an entry is not valid JSON");
            eend = j.at;
            if (buf[estart] != '{')
                return fail("an entry is not an object");
            items++;
            rc = stage_entry(buf, estart, eend, stage, ids, added, &added);
            if (rc != 0)
                return rc;
        }
    } else {
        return fail("not a valid JSON document");
    }
    if (items == 0)
        return fail("the list holds no entry");
    {
        size_t i;
        for (i = 0; i < added; i++)
            free(ids[i]);
    }
    free(ids);
    free(buf);
    printf("staged %zu entries\n", added);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 3)
        return slice(argv[1], argv[2]);
    if (argc == 4 && strcmp(argv[1], "--get") == 0) {
        char *buf = read_file(argv[2]);
        size_t vs, ve;
        char *value;
        Json j;
        int found = 0, rc = 1;
        if (buf == NULL)
            return fail("cannot read the entry");
        j.buf = buf;
        j.size = strlen(buf);
        j.at = 0;
        if (entry_field(buf, 0, j.size, argv[3], &vs, &ve) == 0
            && buf[vs] == '"') {
            value = decode_string(buf, vs, ve);
            if (value != NULL) {
                printf("%s\n", value);
                free(value);
                found = 1;
                rc = 0;
            }
        }
        if (!found)
            fprintf(stderr, "obtainium-parse: no string %s in %s\n", argv[3], argv[2]);
        free(buf);
        return rc;
    }
    fprintf(stderr, "usage: obtainium-parse <list.json> <stage-dir>\n"
                   "       obtainium-parse --get <entry.json> <key>\n");
    return 2;
}
