#!/bin/sh
# The pkexec end of the l69 broker chains. It runs as the fixture user: polkit answers root
# without asking anything, so a root run would never reach PAM nor the broker.
exec su -s /bin/sh dev -c "script -qec 'pkexec /bin/true' /dev/null"
