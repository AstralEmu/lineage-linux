#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Drops the *xperm statements (ioctl numbers above 0xffff) the upstream
# checkpolicy cannot parse; AOSP libsepol does not build on the dev host, so
# upstream SELinuxProject checkpolicy is the compile tool (L18 note).
import re, sys
text = open(sys.argv[1]).read()
def keep(m):
    wide = any(int(v, 16) > 0xffff for v in re.findall(r'0x[0-9a-fA-F]+', m.group(0)))
    if wide:
        sys.stderr.write('dropped: ' + m.group(0).split('\n')[0] + '\n')
    return '' if wide else m.group(0)
open(sys.argv[1], 'w').write(re.sub(r'^[ \t]*(?:allow|neverallow|dontaudit|auditallow)xperm\b[^;]*;', keep, text, flags=re.M))
