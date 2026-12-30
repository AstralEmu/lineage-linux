#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# apk-first (L60): the applications the apk sources already serve leave the
# Flathub catalog, so Discover installs them from apk and keeps Flatpak as the
# fallback for what apk does not serve.
#
# Discover 6.8.4 carries no cross-backend dedup: resources stay per backend
# (libdiscover/resources/ResourcesModel.cpp has no merge) and the flatpak
# backend builds its catalog from an AppStream pool over the metadata flatpak
# materializes per remote (FlatpakBackend::createPool). The dedup therefore
# lives where that catalog exists:
#   1. flatpak remote-modify --filter records the identities, so the flatpak
#      client refuses them;
#   2. the materialized appstream files lose their components, so the pool
#      Discover loads no longer offers them.
# The apk identities come from the sources the apk backend itself uses: the
# appstream catalog URLs of alpine-appstream-data.json (the file
# discover-backend-apk reads) gated by the package indexes of
# /etc/apk/repositories. The gate keeps stale catalog entries (catalog edge,
# indexes of the image channel) from filtering identities apk does not serve,
# and every repository of the image (Alpine and the project apk repository)
# takes part.
# A run over already-filtered data rewrites nothing, so the .path unit settles.
# Every input is parameterized: tests/l38/test.sh drives this script over
# fixture files with no network and no flatpak binary.
set -u

log() { printf "apk-first-filter: %s\n" "$*"; }
die() { printf "apk-first-filter: %s\n" "$*" >&2; exit 1; }

: "${APK_FIRST_CATALOG_JSON:=/usr/share/libdiscover/external-appstream-urls/alpine-appstream-data.json}"
: "${APK_FIRST_REPOSITORIES:=/etc/apk/repositories}"
: "${APK_FIRST_CATALOG_CACHE:=/var/cache/apk-first}"
: "${APK_FIRST_APPSTREAM_ROOT:=/var/lib/flatpak/appstream}"
: "${APK_FIRST_FILTER_FILE:=/var/lib/flatpak/apk-first.filter}"
: "${APK_FIRST_REMOTE:=flathub}"
: "${APK_FIRST_MAX_AGE:=86400}"
: "${APK_FIRST_FLATPAK:=flatpak}"

command -v curl >/dev/null 2>&1 || die "curl is missing"
command -v awk >/dev/null 2>&1 || die "awk is missing"
command -v gzip >/dev/null 2>&1 || die "gzip is missing"
command -v tar >/dev/null 2>&1 || die "tar is missing"

work=$(mktemp -d "${TMPDIR:-/tmp}/apk-first-filter.XXXXXX") || die "no scratch directory"
trap 'rm -rf "$work"' EXIT

fresh() { # <file>: a file exists and is younger than the cache age
	[ -s "$1" ] || return 1
	max_min=$(( (APK_FIRST_MAX_AGE + 59) / 60 ))
	[ "$(find "$1" -type f -mmin +"$max_min" 2>/dev/null)" = "" ] || return 1
	[ "$APK_FIRST_MAX_AGE" -gt 0 ]
}

cache_of() { # <url>: the deterministic cache name for a URL
	printf '%s' "$1" | sha256sum | cut -c1-16
}

fetch() { # <url> <dest>
	curl -sf --max-time 120 -o "$2.fetch" "$1" || return 1
	mv "$2.fetch" "$2"
}

pairs_of() { # <xml.gz> <pairs-out>: appstream components of a catalog, as
	# "folded-id<TAB>id-as-written", for the identity match of step 3
	gzip -dc "$1" | sed 's/></>\n</g' | awk -v out="$2" '
		/^[[:space:]]*<component([ >])/ && !incomp {
			incomp = 1
			cid = ""
			printed = 0
			next
		}
		incomp {
			if (cid == "" && match($0, /<id>[^<]*<\/id>/)) {
				cid = substr($0, RSTART + 4, RLENGTH - 9)
				fold = cid
				sub(/\.desktop$/, "", fold)
				fold = tolower(fold)
			}
			if (!printed && fold != "" && !(fold in seen)) {
				seen[fold] = 1
				print fold "\t" cid >> out
				printed = 1
			}
			if ($0 ~ /^[[:space:]]*<\/component[ >]/)
				incomp = 0
		}'
}

served_ids() { # <catalog xml.gz>: the identities the apk index set serves
	gzip -dc "$1" | sed 's/></>\n</g' | awk 'NR == FNR { p[$0] = 1; next }
		/^[[:space:]]*<component([ >])/ && !incomp {
			incomp = 1
			cid = ""
			hit = 0
			next
		}
		incomp {
			if (cid == "" && match($0, /<id>[^<]*<\/id>/)) {
				cid = substr($0, RSTART + 4, RLENGTH - 9)
				sub(/\.desktop$/, "", cid)
				cid = tolower(cid)
			}
			if (cid != "" && !hit && match($0, /<pkgname>[^<]*<\/pkgname>/)) {
				pkg = substr($0, RSTART + 9, RLENGTH - 19)
				if (pkg in p) {
					print cid
					hit = 1
				}
			}
			if ($0 ~ /^[[:space:]]*<\/component[ >]/)
				incomp = 0
		}' "$pset" -
}

drop_components() { # <xml text-in> <drop-file> <removed-out>: the filtered XML text is stdout
	awk -v filter="$2" -v out="$3" '
		BEGIN {
			while ((getline line < filter) > 0) {
				if (line !~ /^deny app\//)
					continue
				line = substr(line, 10)
				drop[tolower(line)] = 1
			}
			incomp = 0
			removed = 0
		}
		!incomp {
			if ($0 ~ /^[[:space:]]*<component([ >])/) {
				incomp = 1
				buf = $0
				cid = ""
				next
			}
			print
			next
		}
		incomp {
			buf = buf "\n" $0
			if (cid == "" && match($0, /<id>[^<]*<\/id>/)) {
				cid = substr($0, RSTART + 4, RLENGTH - 9)
				sub(/\.desktop$/, "", cid)
				cid = tolower(cid)
			}
			if ($0 ~ /^[[:space:]]*<\/component[ >]/) {
				incomp = 0
				if (cid in drop) {
					removed++
				} else {
					print buf
				}
			}
		}
		END {
			if (incomp) {
				printf "%s\n", buf
			}
			printf "%s\n", removed > out
		}' "$1"
}

# ---- 1. the package index of every apk repository ----------------------------
mkdir -p "$APK_FIRST_CATALOG_CACHE" || die "cannot create the cache directory $APK_FIRST_CATALOG_CACHE"
pset="$work/pset"
apk_repositories=0
if [ -f "$APK_FIRST_REPOSITORIES" ]; then
	if ! grep -E '^(https?|file)://' "$APK_FIRST_REPOSITORIES" > "$work/repos"; then
		log "$APK_FIRST_REPOSITORIES carries no repository line the filter can read"
	fi
	while IFS= read -r repo; do
		name=$(cache_of "$repo")
		idx="$APK_FIRST_CATALOG_CACHE/index-$name.tar.gz"
		if ! fresh "$idx"; then
			if ! fetch "$repo/APKINDEX.tar.gz" "$idx"; then
				log "the index of $repo is not fetchable right now"
			fi
		fi
		if [ -s "$idx" ]; then
			if tar -xOzf "$idx" APKINDEX 2>/dev/null | awk '/^P:/ { print substr($0, 3) }' >> "$pset"; then
				apk_repositories=$((apk_repositories + 1))
			else
				log "cannot read the index of $repo"
			fi
		else
			log "the index of $repo is not reachable and no copy is cached"
		fi
	done < "$work/repos"
else
	log "$APK_FIRST_REPOSITORIES is missing"
fi
if [ "$apk_repositories" -eq 0 ]; then
	log "no apk index read: nothing is filtered and the apk-first rule stays open"
	exit 0
fi

# ---- 2. the appstream identities those indexes serve -------------------------
urls=$(grep -oE '(https?|file)://[^"]+' "$APK_FIRST_CATALOG_JSON") || urls=
if [ -z "$urls" ]; then
	log "no appstream catalog URL in $APK_FIRST_CATALOG_JSON: nothing is filtered"
	exit 0
fi
catalogs=0
: > "$work/apk-ids"
for url in $urls; do
	name=$(cache_of "$url")
	catalog="$APK_FIRST_CATALOG_CACHE/catalog-$name.xml.gz"
	if ! fresh "$catalog"; then
		if ! fetch "$url" "$catalog"; then
			log "the appstream catalog of $url is not fetchable right now"
		fi
	fi
	if [ -s "$catalog" ]; then
		catalogs=$((catalogs + 1))
		served_ids "$catalog" >> "$work/apk-ids" || log "cannot parse the catalog of $url"
	else
		log "the appstream catalog of $url is not reachable and no copy is cached"
	fi
done
if [ "$catalogs" -eq 0 ]; then
	log "no appstream catalog read: nothing is filtered and the apk-first rule stays open"
	exit 0
fi
sort -u "$work/apk-ids" > "$work/apk-ids.sorted"

# ---- 2b. the metadata of the remote, materialized early at boot ----------------
# the boot service runs before the first Discover: the pool Discover builds over
# the materialized appstream files then already carries the filter. A run over
# present metadata does nothing here; later refreshes trigger the .path unit.
active_dirs=0
for dir in "$APK_FIRST_APPSTREAM_ROOT/$APK_FIRST_REMOTE"/*/active; do
	[ -d "$dir" ] && active_dirs=$((active_dirs + 1))
done
if [ "$active_dirs" -eq 0 ]; then
	if ! "$APK_FIRST_FLATPAK" --system update --appstream "$APK_FIRST_REMOTE"; then
		log "flatpak could not materialize the appstream metadata of $APK_FIRST_REMOTE: the filter applies when the metadata exists"
		exit 2
	fi
fi

# ---- 3. the flatpak catalog of the remote and the overlap --------------------
: > "$work/pairs"
: > "$work/active-files"
for dir in "$APK_FIRST_APPSTREAM_ROOT/$APK_FIRST_REMOTE"/*/active; do
	[ -d "$dir" ] || continue
	find "$dir" -name '*.xml.gz' 2>/dev/null >> "$work/active-files"
done
if [ ! -s "$work/active-files" ]; then
	log "no appstream metadata of $APK_FIRST_REMOTE is materialized yet: the filter file is prepared only"
fi
while IFS= read -r f; do
	pairs_of "$f" "$work/pairs" || log "cannot parse the flatpak catalog $f"
done < "$work/active-files"
# the identities the filter file already records stay candidates even when the
# rewritten metadata no longer carries them: a second run then rewrites nothing
if [ -f "$APK_FIRST_FILTER_FILE" ]; then
	awk '{ line = $0; sub(/^deny app\//, "", line); print tolower(line) "\t" line }' \
		"$APK_FIRST_FILTER_FILE" >> "$work/pairs"
fi
awk 'NR == FNR { apk[$0] = 1; next }
	{
		if (split($0, side, "\t") != 2)
			next
		if (side[1] in apk)
			print "deny app/" side[2]
	}' "$work/apk-ids.sorted" "$work/pairs" | sort -u > "$work/filter.new"

wrote_filter=0
if [ ! -f "$APK_FIRST_FILTER_FILE" ] || ! cmp -s "$work/filter.new" "$APK_FIRST_FILTER_FILE"; then
	mkdir -p "$(dirname "$APK_FIRST_FILTER_FILE")" || die "cannot create $(dirname "$APK_FIRST_FILTER_FILE")"
	cat "$work/filter.new" > "$APK_FIRST_FILTER_FILE.tmp.$$" || die "cannot write the filter file"
	mv -f "$APK_FIRST_FILTER_FILE.tmp.$$" "$APK_FIRST_FILTER_FILE" || die "cannot move the filter file in place"
	wrote_filter=1
	log "filter file: $(wc -l < "$work/filter.new") identities in $APK_FIRST_FILTER_FILE"
fi

# ---- 4. the materialized appstream of the remote loses the identity ----------
removed_total=0
status=0
filtered_files=0
while IFS= read -r f; do
	if ! gzip -dc "$f" | sed 's/></>\n</g' > "$work/source.xml" 2>/dev/null; then
		log "cannot read $f"
		status=4
		continue
	fi
	if ! drop_components "$work/source.xml" "$work/filter.new" "$work/removed" > "$work/new.xml"; then
		log "cannot filter $f"
		status=4
		continue
	fi
	removed_total=$((removed_total + $(cat "$work/removed")))
	if [ "$(cat "$work/removed")" -gt 0 ]; then
		gzip -c -1 "$work/new.xml" > "$f.apk-first.tmp.$$" || {
			log "cannot write the filtered $f"
			status=4
			continue
		}
		mv -f "$f.apk-first.tmp.$$" "$f" || {
			log "cannot move the filtered $f in place"
			status=4
			continue
		}
		filtered_files=$((filtered_files + 1))
	fi
done < "$work/active-files"
if [ "$filtered_files" -gt 0 ]; then
	log "$removed_total components left $filtered_files appstream files of $APK_FIRST_REMOTE"
fi

# the remote points at the filter file when it exists and the filter changed
if [ "$wrote_filter" -eq 1 ]; then
	if "$APK_FIRST_FLATPAK" --system remotes 2>/dev/null | grep -qx "$APK_FIRST_REMOTE"; then
		if "$APK_FIRST_FLATPAK" --system remote-modify --filter="$APK_FIRST_FILTER_FILE" "$APK_FIRST_REMOTE"; then
			log "the remote $APK_FIRST_REMOTE follows the filter file"
		else
			log "flatpak cannot record the filter on $APK_FIRST_REMOTE: the installs of the apk-served identities stay open"
			status=6
		fi
	else
		log "the remote $APK_FIRST_REMOTE is absent: the filter file is written only"
	fi
fi

exit $status
