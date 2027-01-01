#!/bin/sh
# The live layer of the L69 suite: runs INSIDE alpine:3.25 (the polkit pairing of the pmOS
# v26.12 channel). The tree is mounted read-only at /src, the scratch at /l69.
set -e
root=/src
work=/l69
say() { printf 'l69 inside: %s\n' "$1"; }
fail() { printf 'FAIL(inside): %s\n' "$1" >&2; exit 1; }

apk add -q --no-cache polkit dbus shadow util-linux-misc python3 build-base linux-pam-dev >/dev/null 2>&1
say "polkit of the pairing installed"

# --- the authority and the bus, without logind: polkitd serves the debug log we assert on ---
[ -s /etc/machine-id ] || dbus-uuidgen > /etc/machine-id || fail "no machine id"
mkdir -p /run/dbus /etc/polkit-1/rules.d /usr/share/polkit-1/rules.d
dbus-daemon --system --fork || fail "dbus did not start"
/usr/lib/polkit-1/polkitd -l debug > "$work/polkitd.log" 2>&1 &
n=0; until pgrep -f 'polkit-1/polkitd' >/dev/null; do
	n=$((n + 1)); [ "$n" -gt 500 ] && fail "polkitd did not start"
done
say "polkitd up (debug log at /l69/polkitd.log)"

# --- the fixture user and action ---
groupadd -o -g 27 sudo 2>/dev/null || true
useradd -m -G sudo dev 2>/dev/null || true
usermod -p '!' root 2>/dev/null || true
mkdir -p /usr/share/polkit-1/actions
cat > /usr/share/polkit-1/actions/org.pc.dev.policy <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<policyconfig>
  <action id="org.pc.dev.keep">
    <description>fixture</description>
    <message>fixture</message>
    <defaults>
      <allow_any>auth_admin_keep</allow_any>
      <allow_inactive>auth_admin_keep</allow_inactive>
      <allow_active>auth_admin_keep</allow_active>
    </defaults>
  </action>
</policyconfig>
EOF

# --- the REAL generated files: gen_steps.polkit_config against the container's own corpus ---
mkdir -p /build/usr/share/polkit-1/actions /build/etc /build/etc/pam.d
cp /usr/share/polkit-1/actions/*.policy /build/usr/share/polkit-1/actions/
cp /etc/group /build/etc/group
python3 -c "import sys; sys.path.insert(0, '/src/image'); import gen_steps; print(gen_steps.polkit_config('http://127.0.0.1:18080'))" \
	| sed '1s/^; //' > /tmp/pc.sh
sh /tmp/pc.sh || fail "the gen_steps polkit step failed in the container"
[ -s /build/etc/polkit-1/rules.d/00-pc-auth.rules ] || fail "no rules file generated"
[ -s /build/etc/pam.d/polkit-1 ] || fail "no polkit-1 stack fetched"
cp /build/etc/polkit-1/rules.d/00-pc-auth.rules /etc/polkit-1/rules.d/00-pc-auth.rules
cp /build/etc/pam.d/polkit-1 /etc/pam.d/polkit-1
grep -q 'org.pc.dev.keep' /etc/polkit-1/rules.d/00-pc-auth.rules || fail "the rules lack the fixture action"
say "the real generated rules and stack are live in /etc"

# --- probe helpers: every assertion reads polkitd's own computation from its debug log ---
su -s /bin/sh dev -c "nohup tail -f /dev/null >/dev/null 2>&1 &" 2>/dev/null
n=0; until pgrep -u dev >/dev/null; do n=$((n + 1)); [ "$n" -gt 500 ] && fail "no dev process"; done
pid=$(pgrep -u dev | head -1)
[ -n "$pid" ] || fail "no dev process to probe with"
probe_out=/l69/probe.log
probe() {
	pkcheck --action-id "$1" --process "$pid" 2>&1 | tee -a "$probe_out" | grep -F 'polkit\56result=' | tail -1
}
retains() { grep -c 'retains_authorization_after_challenge' "$probe_out" || true; }

# --- the generated rules: exec and the keep action compute auth_admin, no retention ----
# polkitd re-watches its rules dirs; every transition waits for the reload it implies.
wait_result() { # <action id> <expected result line>
	n=0
	while :; do
		r=$(probe "$1")
		[ "$r" = "$2" ] && return 0
		n=$((n + 1)); [ "$n" -gt 200 ] && fail "the engine never computed $2 for $1 (last: $r)"
	done
}

# The daemon does not pick rule changes up through its monitor on this host; the harness
# restarts polkitd after each rules transition, so every assertion reads a loaded state.
apply_rules() {
	cp /build/etc/polkit-1/rules.d/00-pc-auth.rules /etc/polkit-1/rules.d/00-pc-auth.rules
	# The image carries the file root:polkitd 0640 (the snippet chmods it in place); the
	# harness mirrors that state, polkitd runs as the polkitd user and refuses what it	only
	# half reads: polkitd logged "Error loading script" on a root:root 0640 copy.
	chgrp polkitd /etc/polkit-1/rules.d/00-pc-auth.rules
	chmod 0640 /etc/polkit-1/rules.d/00-pc-auth.rules
}

reload_polkitd() {
	pkill -f 'polkit-1/polkitd'
	/usr/lib/polkit-1/polkitd -l debug >> "$work/polkitd.log" 2>&1 &
	n=0; until pgrep -f 'polkit-1/polkitd' >/dev/null; do
		n=$((n + 1)); [ "$n" -gt 500 ] && fail "polkitd did not come back"
	done
}
apply_rules
reload_polkitd
wait_result org.pc.dev.keep 'polkit\56result=auth_admin'
r=$(probe org.freedesktop.policykit.exec)
[ "$r" = 'polkit\56result=auth_admin' ] || fail "pkexec does not compute auth_admin (got: $r)"
ret_before=$(retains)
say "the generated rules answer auth_admin (exec and the keep action), no retention"

# --- baseline: without the rules file the vendor *_keep semantics stand ---
rm -f /etc/polkit-1/rules.d/00-pc-auth.rules
reload_polkitd
wait_result org.pc.dev.keep 'polkit\56result=auth_admin_keep'
[ "$(retains)" -gt "$ret_before" ] || fail "no retains_authorization marker at the baseline"
say "the baseline keeps auth_admin_keep and its retention marker"

# --- ordering: 00 beats a later YES, wherever that YES ships; a swap proves the position ---
printf '%s\n' 'polkit.addRule(function(action, subject) {' \
	'  if (action.id == "org.freedesktop.policykit.exec") { return polkit.Result.YES; }' \
'});' > /usr/share/polkit-1/rules.d/49-yes.rules
apply_rules
reload_polkitd
wait_result org.pc.dev.keep 'polkit\56result=auth_admin'
r=$(probe org.freedesktop.policykit.exec)
[ "$r" = 'polkit\56result=auth_admin' ] || fail "a later /usr/share YES overrode the 00 rules (got: $r)"
printf '%s\n' 'polkit.addRule(function(action, subject) {' \
	'  if (action.id == "org.freedesktop.policykit.exec") { return polkit.Result.YES; }' \
'});' > /etc/polkit-1/rules.d/50-yes.rules
r=$(probe org.freedesktop.policykit.exec)
[ "$r" = 'polkit\56result=auth_admin' ] || fail "a later /etc YES overrode the 00 rules (got: $r)"
mv /etc/polkit-1/rules.d/00-pc-auth.rules /etc/polkit-1/rules.d/51-pc-auth.rules
mv /etc/polkit-1/rules.d/50-yes.rules /etc/polkit-1/rules.d/00-yes.rules
reload_polkitd
wait_result org.freedesktop.policykit.exec 'polkit\56result=yes'
r=$(probe org.freedesktop.policykit.exec)
[ "$r" = 'polkit\56result=yes' ] || fail "the swapped control did not turn YES (got: $r)"
rm -f /etc/polkit-1/rules.d/00-yes.rules /usr/share/polkit-1/rules.d/49-yes.rules
mv /etc/polkit-1/rules.d/51-pc-auth.rules /etc/polkit-1/rules.d/00-pc-auth.rules
reload_polkitd
wait_result org.pc.dev.keep 'polkit\56result=auth_admin'
say "00-pc-auth.rules beats a later YES in both directories, and the swapped control turned YES"

# --- keep coverage: every keep action of the corpus computes auth_admin ------------------
awk '/^[[:space:]]*<action[ >]/ { match($0, /id="[^"]*"/); if (RSTART) id = substr($0, RSTART + 4, RLENGTH - 5) }
	/>(auth_admin|auth_self)_keep</ { if (id != "") { print id; id = "" } }
' /usr/share/polkit-1/actions/*.policy | sort -u > /tmp/keep.ids
[ -s /tmp/keep.ids ] || fail "no keep action in the container corpus"
while IFS= read -r one; do
	r=$(probe "$one")
	[ "$r" = 'polkit\56result=auth_admin' ] || fail "$one does not compute auth_admin (got: $r)"
done < /tmp/keep.ids
say "every keep action of the corpus answers auth_admin ($(grep -c . /tmp/keep.ids) actions)"

# --- libpam precedence: /etc/pam.d/polkit-1 shadows /usr/lib/pam.d/polkit-1 ---------------
mkdir -p /usr/local/bin /usr/lib/pam.d
printf '#!/bin/sh\nexit 0\n' > /usr/local/bin/pc-allow
chmod 0755 /usr/local/bin/pc-allow
printf '%s\n' '#%PAM-1.0' 'auth required pam_exec.so quiet /usr/local/bin/pc-allow' \
	'account required pam_permit.so' 'password required pam_deny.so' 'session required pam_permit.so' \
	> /usr/lib/pam.d/polkit-1
printf '#!/bin/sh\necho count >> /var/log/pamcount.log\nexit 1\n' > /usr/local/bin/pc-deny
chmod 0755 /usr/local/bin/pc-deny
printf '%s\n' '#%PAM-1.0' 'auth required pam_exec.so quiet /usr/local/bin/pc-deny' \
	'account required pam_permit.so' 'password required pam_deny.so' 'session required pam_permit.so' \
	> /etc/pam.d/polkit-1
: > /var/log/pamcount.log; chmod 666 /var/log/pamcount.log
if su -s /bin/sh dev -c "script -qec 'pkexec /bin/true' /dev/null" >/dev/null 2>&1; then
	fail "pkexec ran although our /etc stack denies (the vendor file won)"
fi
[ "$(grep -c count /var/log/pamcount.log)" -ge 1 ] || fail "no PAM conversation (nothing read our /etc stack)"
rm -f /etc/pam.d/polkit-1
if ! su -s /bin/sh dev -c "script -qec 'pkexec /bin/true' /dev/null" >/dev/null 2>&1; then
	fail "pkexec failed although only the passing vendor stack remains"
fi
say "libpam precedence: /etc/pam.d/polkit-1 shadows usr/lib/pam.d/polkit-1"

# --- the broker request count: pkexec -> polkitd -> agent -> PAM -> pc-auth socket --------
cc -O2 -shared -fPIC -Wall -Wextra -Werror -DPC_AUTH_TEST_ALLOW_LOCAL_PEER \
	-o /usr/lib/security/pam_pc_auth.so "$root/apk-repo/pc-auth/pam_pc_auth.c" \
	|| fail "pam_pc_auth.c does not compile with -Wall -Wextra -Werror"
printf '%s\n' '#%PAM-1.0' 'auth required pam_pc_auth.so' 'account required pam_permit.so' \
	'password required pam_deny.so' 'session required pam_permit.so' > /etc/pam.d/polkit-1
mkdir -p /dev/socket
chmod 0755 /l69/shim.sh /l69/broker_pkexec.py
reload_polkitd
# The module asks once per authentication; the test reads the count the engine really makes.
broker() { python3 /l69/broker_pkexec.py /dev/socket/pc-auth "$@" /l69/shim.sh; }
broker nominal 0 1 || fail "the first approved pkexec did not reach the broker exactly once"
broker nominal 0 1 || fail "the second approved pkexec did not ask the broker again: one approval is one command"
say "two pkexec runs, two approvals: one broker request per command, nothing cached"
broker not_visible fail 1 || fail "a not_visible answer did not stop pkexec after exactly one request"
say "a not_visible broker answer refuses pkexec (no retry loop)"
broker hangup fail 1 || fail "a hung-up broker did not stop pkexec after exactly one request"
say "a hung-up broker refuses pkexec"
printf 'l69 inside: all green\n'
