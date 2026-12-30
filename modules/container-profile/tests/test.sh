#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The container-profile module: the contract declaration, the product fragment
# run by a host make, and the privileged kernel probe (runs as root only, for the
# real unshare the profile relies on). The daemon's profile behaviour is
# PcTerminal's test_profile.c, run by the l6 harness.
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/container-profile.XXXXXX") || exit 2
trap 'rm -rf "$work"' EXIT
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { grep -Fq -- "$2" "$1" || die "$3: missing '$2' in $1"; }
lacks() { ! grep -Fq -- "$2" "$1" || die "$3: unexpected '$2' in $1"; }

# The product fragment: the one copy, the path the daemon reads, no other wiring.
mk=$root/modules/container-profile/overlay/product.mk
has "$mk" 'PRODUCT_COPY_FILES +=' 'product.mk (copy)'
has "$mk" "options.conf:\$(TARGET_COPY_OUT_SYSTEM_EXT)/etc/container-profile/options.conf" \
    'product.mk (the conf path the daemon reads)'
lacks "$mk" 'PRODUCT_SYSTEM_EXT_PROPERTIES' 'product.mk (no property wiring)'
lacks "$mk" 'SOONG_CONFIG' 'product.mk (no Soong configuration)'

# A host make includes the fragment: the copy value is exactly this one line.
cat > "$work/board.mk" <<MK
TARGET_COPY_OUT_SYSTEM_EXT := system_ext
include $mk
all:
	@printf '%s\n' '\$(PRODUCT_COPY_FILES)'
MK
(cd "$work" && make -s -f board.mk) > "$work/out" 2>&1 \
    || die "make refused the fragment: $(cat "$work/out")"
[ "$(cat "$work/out")" = 'vendor/extra/container-profile/options.conf:system_ext/etc/container-profile/options.conf' ] \
    || die "the copy line: $(cat "$work/out")"

# The contract declares the module, without sources, with the option and its default.
python3 -I - "$root/contract/interfaces.json" "$root" <<'PY'
import json, sys
from pathlib import Path
contract = json.load(open(sys.argv[1], encoding="utf-8"))
module = next((m for m in contract.get("modules") or [] if m["name"] == "container-profile"), None)
assert module, "the contract does not declare container-profile"
assert module["sources"] == [], "container-profile must be a module without sources"
option = module["options"]["container_profile"]
assert option["default"] == "confined", "the default profile is confined"
assert option["description"].strip(), "the option carries a description"
for value in module["files"]:
    assert (Path(sys.argv[2]) / value).is_file(), f"{value} is missing"
PY

# The setgroups error of the privileged exec fails loud (audit L61 2.1, L64):
# the run_command privileged branch must not swallow it: a setgroups error
# would exec a root process whose identity work did not complete.
p7=$root/modules/linux/patches/PcTerminal/0007-containerd-profile.patch
has "$p7" 'if (setgroups(0, NULL))' '0007 (the privileged setgroups call)'
has "$p7" 'fail_exit(status, "setgroups"' '0007 (the setgroups error fails loud)'
lacks "$p7" 'errno = 0; /* denied in host trials */' '0007 (no setgroups swallow)'

# The privileged kernel probe: the real unshare(2) of a privileged container
# start (no CLONE_NEWUSER, so the caller keeps its identity and capabilities),
# and the child being pid 1 of a new PID namespace. Needs root; a user run
# prints that and nothing more.
if [ "$(id -u)" = 0 ]; then
    cc -O1 -Wall -Wextra -Werror -std=gnu11 -o "$work/privileged-probe" -x c - <<'C'
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <unistd.h>
#include <sys/wait.h>
/* The namespaces of a privileged container start: no user namespace, so the
 * identities and capabilities of the caller are kept. */
int main(void)
{
	int flags = CLONE_NEWNS | CLONE_NEWPID | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWCGROUP;
	if (fork() == 0) {
		if (unshare(flags))
			return 2;
		/* The daemon's sequence (sysops_linux.c run_namespace_child): root,
		 * then one more fork whose child is the pid 1 of the PID namespace. */
		if (getuid() != 0)
			return 4;
		pid_t init = fork();
		if (init == 0)
			_exit(getpid() == 1 && getuid() == 0 ? 0 : 3);
		int code;
		(void)wait(&code);
		_exit(WIFEXITED(code) ? WEXITSTATUS(code) : 1);
	}
	int code;
	(void)wait(&code);
	return WIFEXITED(code) ? WEXITSTATUS(code) : 1;
}
C
    "$work/privileged-probe" \
        || die "the privileged namespace start failed: the kernel refused what the profile relies on"
    printf 'privileged kernel probe: ok\n'
else
    printf 'privileged kernel probe: skipped, it runs as root only\n'
fi

printf 'container-profile tests passed\n'
