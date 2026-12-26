#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Writes the shell steps the qemu VM runs to assemble the postmarketOS rootfs: seed what
# apk-tools 3 needs from the build server over http, install the packages, put the files the
# container contract names in place, then stream the raw tar of the rootfs to the 9p share
# (the host compresses it: xz of a gibibyte is too slow emulated). Every input stays
# downloadable and checkable on the host.
import argparse
import json


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, help="steps.json to write")
    p.add_argument("--packages", required=True, help="comma separated apk package list")
    p.add_argument(
        "--http-base", required=True, help="base of the build server seen from the VM"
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
        "; mkdir -p /build/etc/sudoers.d"
        "; " + w + "sudoers-pc -O /build/etc/sudoers.d/50-pc-no-passwd"
        "; chmod 440 /build/etc/sudoers.d/50-pc-no-passwd"
        "; [ -f /build/etc/machine-id ] || : > /build/etc/machine-id"
        "; apk --root /build update > /hostshare/apk-update.log 2>&1;"
    )
    tar = "tar -C /build -c . | xz -1 -T0 > /hostshare/rootfs.tar.xz; [ -s /hostshare/rootfs.tar.xz ] && echo TARIOK"
    steps = [[mount, 120], [seed, 180], [add, 480], [config, 240], [tar, 900]]
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(json.dumps(steps))
    print("steps written: " + args.out + " (" + str(len(steps)) + " steps)")


main()
