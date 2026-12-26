# pc-hid: the ROM helper of the containers for USB HID

The helper of the ROM the owner asked for (ticket L39, "un helper dans la ROM
pour les trucs comme l'usb hid", for a ROM that integrates Kali NetHunter Pro's
kind of tooling): the console acts as a USB keyboard (or any HID device its
report descriptor declares) toward a second machine, and a container drives it.

A **vendor** init daemon, the shape the platform itself gives the USB gadget
HAL: coredomain.te forbids every coredomain to write configfs and exempts only
init and system_server, and the gadget HAL (`hal_usb_gadget_server`) is the one
domain the platform grants it to. The helper copies that shape instead of
weakening any neverallow.

One step in a caller's workflow:

```yaml
      - name: Add the pc-hid extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: pc-hid
          tree: ${{ github.workspace }}/lineage
```

Or from the command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module pc-hid
```

## What it adds to a tree

- `pc-hid` (`overlay/pc-hid.c`): a vendor daemon with four commands.
  `setup` builds the gadget in configfs, `enable` binds it on the USB
  controller, `disable` gives the controller back, `relay` is the service
  command: it serves the `pc-hid` socket and forwards every report to
  `/dev/hidg0`.
- `pc-hid.rc`: the init service, disabled at boot. `persist.pc_hid.enabled=1`
  starts it, `0` stops it (the stop runs the disable sequence first).
- `sepolicy/vendor`: its dedicated domain (`pc_hid`, vendor private), the
  labels of its exec, socket, data folder and `/dev/hidg*`, and its public
  vendor API (`public/pc_hid_types.te`: `pc_hid_socket`, `pc_hid_device`) so
  the daemon's own targeted rules (PcTerminal, the L18 enforcing route) can
  name them for the containers. Targeted rules on a dedicated domain, the
  policy shape the owner confirmed (L18, note l.327578): no neverallow
  weakened, nothing permissive. The container-client rules of the enforcing
  route stay with PcTerminal's policy: a system_ext or platform policy cannot
  name a vendor domain.
- `product.mk`: `PRODUCT_PACKAGES += pc-hid` (the init rc travels with the
  binary through its `init_rc`).

## The socket protocol

Stream socket `/dev/socket/pc-hid` (0666, like pc-containerd's), one client at
a time. Each report is exactly `report_length` bytes of the function (8 for
the keyboard descriptor shipped), and pc-hid forwards them to `/dev/hidg0` as
is. Today the containers connect already: their processes run in the
permissive `pc_containerd` domain (L18's standing state). When the ROM
enforces, the rule the connection needs is one targeted line in PcTerminal's
daemon policy (`unix_socket_connect(pc_containerd, pc_hid, pc_hid)`),
nothing here.
The client's bytes are never rewritten: a Kali or other HID tool speaks the
device's own report format. A partial report waits in the buffer, and a
closed client hands the socket to the next one.

## The cost, and what is safe

`enable` takes the USB controller from the ROM's gadget: adb over USB stops
with it, and `disable` gives the controller back to the gadget it took it
from (recorded in `/data/misc/pc-hid/state`). Boot stays safe: the service is
disabled and nothing binds on boot. The controller is taken only when a caller
sets `persist.pc_hid.enabled` (adb root today, the PcTerminal app later), or
runs `pc-hid enable` by hand.

`setup` never binds anything: it makes the gadget and its HID function, and
`/dev/hidg0` appears with the function. The kernel of the Thor carries
CONFIG_USB_CONFIGFS_F_HID=y (read from `/proc/config.gz` of the running ROM,
kernel 5.15.227, ROM c02e22c), so no kernel fragment is shipped here.

## Tests

`tests/test.sh` compiles the helper, runs it on a fake configfs tree (the
sequence of setup, the takeover of enable, the give-back of disable, the relay
of the socket to the device file), proves the takeover check bites on a broken
copy, and compiles the module's policy against the pinned platform policy
(checkpolicy, like the l18 tests). The UDC bind itself was never run against
the console in this ticket: it drops adb, and the owner was away.
