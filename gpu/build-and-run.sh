#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Build the render check next to this script and run it.
# usage: build-and-run.sh <work-dir> [driver-substring]
set -eu
src=$(cd "$(dirname "$0")" && pwd)
work=$1
shift
mkdir -p "$work"
glslangValidator -V "$src/triangle.vert" -o "$work/vert.spv" >/dev/null
glslangValidator -V "$src/triangle.frag" -o "$work/frag.spv" >/dev/null
${CC:-cc} -std=c11 -O2 -Wall -Wextra -Werror "$src/vk-offscreen.c" -o "$work/vk-offscreen" -lvulkan
"$work/vk-offscreen" "$work/vert.spv" "$work/frag.spv" "$work/render.ppm" "$@"
