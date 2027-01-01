#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Writes the shell steps the qemu VM runs to assemble the postmarketOS rootfs: seed what
# apk-tools 3 needs from the build server over http, install the packages, configure the
# Flathub remote and the apk-first filter inside the rootfs (L60), put the files the
# container contract names in place, then stream the raw tar of the rootfs to the 9p share
# (the host compresses it: xz of a gibibyte is too slow emulated). Every input stays
# downloadable and checkable on the host.
import argparse
import json


def polkit_config(http_base):
    # L69: pkexec of the container is answered like sudo (L67): the polkit-1 service gets
    # exactly the pam-sudo stack, and the rules force AUTH_ADMIN on pkexec and on every
    # action a vendor policy would cache, so one approval stands for one command and
    # nothing is ever answered YES. The action ids come from the installed vendor policies;
    # the file is 00- so it sorts first: the first matching rule of the engine wins.
    w = "wget -q " + http_base.rstrip("/") + "/share/"
    return (
        "; mkdir -p /build/etc/polkit-1/rules.d"
        "; " + w + "pam-sudo -O /build/etc/pam.d/polkit-1"
        "; ids=$(awk '/^[[:space:]]*<action[ >]/"
        ' { match($0, /id="[^"]*"/); if (RSTART) id = substr($0, RSTART + 4, RLENGTH - 5) }'
        ' />(auth_admin|auth_self)_keep</ { if (id != "") { print id; id = "" } }'
        "' /build/usr/share/polkit-1/actions/*.policy | sort -u)"
        "; { printf '%s\\n'"
        " '// L69: pkexec and every *_keep action ask the device credential again, every time.'"
        " 'polkit.addAdminRule(function(action, subject) { return [\"unix-group:sudo\"]; });'"
        " ''"
        " 'polkit.addRule(function(action, subject) {'"
        " '  var a = {'"
        " '    \"org.freedesktop.policykit.exec\": 1,'"
        ' ; for i in $ids; do printf \'    "%s": 1,\\n\' "$i"; done'
        " ; printf '%s\\n'"
        " '  };'"
        " '  if (action.id in a) { return polkit.Result.AUTH_ADMIN; }'"
        " '})' ; } > /build/etc/polkit-1/rules.d/00-pc-auth.rules"
        "; chown 0:$(awk -F: '$1 == \"polkitd\" { print $3 }' /build/etc/group)"
        " /build/etc/polkit-1/rules.d/00-pc-auth.rules"
        "; chmod 0640 /build/etc/polkit-1/rules.d/00-pc-auth.rules;"
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, help="steps.json to write")
    p.add_argument("--packages", required=True, help="comma separated apk package list")
    p.add_argument(
        "--http-base", required=True, help="base of the build server seen from the VM"
    )
    p.add_argument(
        "--flatpak-remote-url",
        help="the .flatpakrepo of the flatpak fallback configured in the rootfs; "
        "empty or absent leaves no flatpak step",
    )
    args = p.parse_args()
    w = "wget -q " + args.http_base.rstrip("/") + "/share/"
    mount = "mkdir -p /hostshare && mount -t 9p -o trans=virtio hostshare /hostshare; df -h /hostshare | tail -2"
    seed = (
        "rm -rf /build"
        "; mkdir -p /build/usr/bin /build/usr/sbin /build/usr/lib"
        " /build/etc/apk/keys /build/lib/apk/db"
        "; ln -s usr/bin /build/bin; ln -s usr/sbin /build/sbin; ln -s usr/lib /build/lib"
        "; cp -r /usr/share/apk/keys/* /build/usr/share/apk/keys/ 2>/dev/null"
        "; cp /etc/apk/keys/* /build/etc/apk/keys/ 2>/dev/null"
        "; " + w + "pmos.pub -O /build/etc/apk/keys/build.postmarketos.org.rsa.pub"
        "; cp /etc/resolv.conf /build/etc/"
        "; " + w + "repositories -O /build/etc/apk/repositories"
        '; date -u -s "$(wget -q '
        + args.http_base.rstrip("/")
        + '/share/hostdate -O -)"'
        "; : > /build/etc/apk/world; : > /build/lib/apk/db/installed; apk add xz"
    )
    add = (
        "apk --root /build add "
        + args.packages.replace(",", " ")
        + "; apk --root /build list --installed | wc -l > /hostshare/pkgcount;"
    )
    config = (
        "ln -sf /usr/lib/systemd/systemd /build/sbin/init"
        "; mkdir -p /build/usr/lib/tmpfiles.d"
        "; " + w + "tmpfiles-pc.conf -O /build/usr/lib/tmpfiles.d/30-pc-containerd.conf"
        # L67: the sudoers of the container user grants nothing by itself; the PAM stack of
        # sudo requires pam_pc_auth through the pc-auth socket, one approval per command.
        "; mkdir -p /build/etc/sudoers.d /build/etc/pam.d"
        "; " + w + "sudoers-pc -O /build/etc/sudoers.d/50-pc-auth"
        "; chmod 440 /build/etc/sudoers.d/50-pc-auth"
        "; " + w + "pam-sudo -O /build/etc/pam.d/sudo"
        "; [ -f /build/etc/machine-id ] || : > /build/etc/machine-id"
        "; apk --root /build update > /hostshare/apk-update.log 2>&1"
        + polkit_config(args.http_base)
    )
    if args.flatpak_remote_url:
        # the remote is recorded by the flatpak of the rootfs itself, in its chroot: the
        # /dev and /proc mounts answer the ostree keyring reads of remote-add; the base
        # config string already ends with its own separator
        config += (
            "mkdir -p /build/dev /build/proc /build/var/lib/flatpak"
            "; mount -o bind /dev /build/dev && mount -t proc proc /build/proc"
            "; chroot /build /usr/bin/flatpak --system remote-add --if-not-exists flathub "
            + args.flatpak_remote_url
            + "; chroot /build /usr/bin/flatpak --system remotes"
            "; umount /build/proc /build/dev"
            "; grep -q 'flathub' /build/var/lib/flatpak/repo/config"
            "; mkdir -p /build/usr/libexec /build/usr/lib/systemd/system"
            " /build/etc/systemd/system/multi-user.target.wants"
            "; " + w + "apk-first-filter -O /build/usr/libexec/apk-first-filter"
            "; chmod 0755 /build/usr/libexec/apk-first-filter"
            "; "
            + w
            + "apk-first-filter.service -O /build/usr/lib/systemd/system/apk-first-filter.service"
            "; "
            + w
            + "apk-first-filter.path -O /build/usr/lib/systemd/system/apk-first-filter.path"
            '; sed "s|%ARCH%|$(uname -m)|"'
            " /build/usr/lib/systemd/system/apk-first-filter.path"
            " > /build/usr/lib/systemd/system/apk-first-filter.path.out"
            "; mv /build/usr/lib/systemd/system/apk-first-filter.path.out"
            " /build/usr/lib/systemd/system/apk-first-filter.path"
            "; ln -sf ../../../usr/lib/systemd/system/apk-first-filter.service"
            " /build/etc/systemd/system/multi-user.target.wants/apk-first-filter.service"
            "; ln -sf ../../../usr/lib/systemd/system/apk-first-filter.path"
            " /build/etc/systemd/system/multi-user.target.wants/apk-first-filter.path"
        )
    tar = "tar -C /build -c . | xz -1 -T0 > /hostshare/rootfs.tar.xz; [ -s /hostshare/rootfs.tar.xz ] && echo TARIOK"
    steps = [[mount, 120], [seed, 180], [add, 480], [config, 360], [tar, 900]]
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(json.dumps(steps))
    print("steps written: " + args.out + " (" + str(len(steps)) + " steps)")


if __name__ == "__main__":
    main()
