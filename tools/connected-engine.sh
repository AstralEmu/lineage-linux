#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Container engine of the connected build (Astraloid overlay + Linux stack): a
# pass-through to podman or docker that completes Astraloid's prepare container.
#
# Astraloid's CLI (astraloid, run with CONTAINER_ENGINE naming this script) runs
# its prepare container with /astraloid/scripts/in-container.sh prepare <step>
# and then a separate compile container that mounts the signing keys and the
# writable ccache. The overlay is copied to vendor/extra by apply_overlay inside
# the prepare script, so the Linux stack of this repository can only be
# installed after it and before the compile container starts (the compile
# script never calls apply_overlay). This shim rewrites that one prepare run:
# it mounts the lineage-linux repository read-only at /repo and runs
# tools/integrate.py apply right after the Astraloid prepare phase, in the same
# keyless container. Every other call (--version, build, container, the compile
# and check runs) passes through untouched.
#
#   LINEAGE_REPO            host path of the lineage-linux checkout, /repo in the container
#   LINEAGE_SOURCES         space-separated names of the sources to integrate
#   REAL_CONTAINER_ENGINE   the engine to pass through to; empty detects podman or docker
set -euo pipefail

die() { printf 'connected-engine: %s\n' "$*" >&2; exit 1; }

real=${REAL_CONTAINER_ENGINE:-}
if [ -z "$real" ]; then
    for candidate in podman docker; do
        if command -v "$candidate" >/dev/null 2>&1; then
            real=$candidate
            break
        fi
    done
fi
[ -n "$real" ] || die "podman or docker is required on the runner"

args=("$@")
script=/astraloid/scripts/in-container.sh
if [ "${args[0]:-}" = run ]; then
    for ((i = 1; i + 2 < ${#args[@]}; i++)); do
        if [ "${args[i]}" = "$script" ] && [ "${args[i + 1]}" = prepare ] &&
            { [ "${args[i + 2]}" = build ] || [ "${args[i + 2]}" = all ]; }; then
            repo=${LINEAGE_REPO:-}
            [ -n "$repo" ] || die "LINEAGE_REPO must name the lineage-linux checkout"
            [ -d "$repo/tools" ] || die "LINEAGE_REPO does not hold this repository: $repo"
            sources=${LINEAGE_SOURCES:-}
            [ -n "$sources" ] || die "LINEAGE_SOURCES must name the sources to integrate"
            command="set -eo pipefail; $script prepare ${args[i + 2]} && python3 /repo/tools/integrate.py apply /tree"
            for name in $sources; do
                [[ $name =~ ^[A-Za-z][A-Za-z0-9_.-]*$ ]] || die "bad source name: $name"
                command+=" --source $name"
            done
            # Options come before the image: the read-only mount goes right before
            # the image argument, which sits just before the script path.
            exec "$real" "${args[@]:0:i-1}" -v "$repo:/repo:ro" "${args[i - 1]}" bash -c "$command"
        fi
    done
fi
exec "$real" "$@"
