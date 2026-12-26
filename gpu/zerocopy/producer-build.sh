#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Build the chroot producer inside the distribution rootfs.
# usage: producer-build.sh <source-dir> <out-dir>
set -eu
src=${1:?usage: producer-build.sh <source-dir> <out-dir>}
out=${2:?usage: producer-build.sh <source-dir> <out-dir>}
mkdir -p "$out"
${CC:-cc} -std=c11 -O2 -Wall -Wextra -Werror "$src/producer.c" "$src/wire.c" \
    -o "$out/l2-producer" -lvulkan
printf 'producer-build: %s\n' "$out/l2-producer"
