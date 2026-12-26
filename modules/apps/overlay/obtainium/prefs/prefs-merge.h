/* SPDX-License-Identifier: MPL-2.0 */
#ifndef OBTAINIUM_PREFS_MERGE_H
#define OBTAINIUM_PREFS_MERGE_H

/* Merges into existing_xml the entries of template_xml whose name="..."
 * attribute is absent from existing_xml. An entry already present keeps its
 * value: what the app or the user set always wins.
 * existing_xml may be NULL or empty, meaning "no preferences file yet".
 * On success returns 0 and stores a malloc()ed string in *out.
 * Returns -1 when the template or the existing file has no closing </map>
 * tag: a malformed file is never overwritten. */
int prefs_merge(const char *existing_xml, const char *template_xml, char **out);

#endif
