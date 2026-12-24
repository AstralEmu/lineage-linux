# pixel-shift extension module

Burn-in mitigation for OLED panels: a service inside system_server moves the
content of every panel by a few pixels over time, without any framework patch.
It publishes no binder interface, asks for no permission and shows no
notification. The module is opt-in: nothing detects the panel technology, so
install it on devices with OLED panels.

One step in a caller's workflow:

```yaml
      - name: Add the pixel-shift extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: pixel-shift
          tree: ${{ github.workspace }}/lineage
```

Or from the command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module pixel-shift
```

## Behaviour

- every 60 s of uptime the offset advances one pixel along a serpentine walk of
  the square of radius 4 px (the scheme of
  `BurnInProtectionHelper#adjustOffsets`);
- every four hours of walk, a 30 s hold at 8 px on each of the four sides;
- every display that is not virtual or overlay is shifted, enumerated at each
  step; on shutdown every panel goes back to (0, 0);
- the delay counts uptime, so a sleeping device is never woken.

## What it adds to a tree

`vendor/extra/pixel-shift/` (a copy of `overlay/`): the
`pixelshift-service` jar on the system_server classpath
(`PRODUCT_SYSTEM_SERVER_JARS_EXTRA`) and the static `PixelShiftOverlay`, which
registers the service in `config_deviceSpecificSystemServices`.

## Conflicts to check on your device

- A resource overlay replaces the whole `config_deviceSpecificSystemServices`
  array. A device or ROM that already fills it (some TV and automotive trees do)
  would lose its services: search the tree with
  `grep -r config_deviceSpecificSystemServices device vendor hardware` first.
- A device with `config_enableBurnInProtection` set to true already shifts the
  default display through the same `setDisplayOffsets` call: the two would
  overwrite each other.

## Tests

`bash modules/pixel-shift/tests/test.sh` (JDK required) runs the walk, the
schedule and the service on the host JVM, the platform API being stubbed under
`tests/stubs`, then checks the packaging contract.

## Not verified

No Soong build, no boot and no device observation: compilation against the real
platform API, the start of the service and the visible shift are unproven.
