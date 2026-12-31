#!/bin/bash
# usage: build.sh <sepolicy> <out.conf> [extra private dir]...
# The extra dirs are the module policy fragments: the patched pc_containerd.te and
# the shape probes of shapes-refusals.te; several may be passed.
set -euo pipefail
sp=$1; out=$2; shift 2
files=()
for n in security_classes initial_sids access_vectors global_macros neverallow_macros mls_macros mls_decl mls policy_capabilities te_macros attributes ioctl_defines ioctl_macros nlmsg_defines nlmsg_macros '*.te' roles_decl roles users initial_sid_contexts fs_use genfs_contexts port_contexts; do
  for d in "$sp/public" "$sp/private" "$@"; do
    for f in "$d"/$n; do [ -f "$f" ] && files+=("$f"); done
  done
done
defs=(-D mls_num_sens=1 -D mls_num_cats=1024 -D target_build_variant=user -D target_with_dexpreopt=true -D target_arch=arm64 -D target_with_asan=false -D target_with_native_coverage=false -D target_full_treble=true -D target_compatible_property=true -D target_treble_sysprop_neverallow=true -D target_enforce_sysprop_owner=true -D target_exclude_build_test=false -D target_requires_insecure_execmem_for_swiftshader=false -D target_enforce_debugfs_restriction=true -D target_recovery=false -D target_board_api_level=202604)
while read -r flag; do v=true; defs+=(-D "target_flag_$flag=$v"); done < <(grep -ohE 'is_flag_(enabled|disabled)\([A-Z0-9_]+' "${files[@]}" | sed 's/.*(//' | sort -u)
m4 --fatal-warnings "${defs[@]}" -s "$sp/flagging/flagging_macros" "${files[@]}" > "$out"
