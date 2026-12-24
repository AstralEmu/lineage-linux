# dock extension module

A Quick Settings tile choosing between two dock profiles:

- **desktop**: desktop windowing is on, so a display connected over the USB-C
  dock shows the freeform desktop environment with its taskbar (the Android
  desktop experience);
- **console**: desktop windowing is deterministically off, the behaviour the
  device ships (the connected display follows the plain mirror/second-screen
  behaviour), which is the console use of the device.

The switch writes the desktop mode developer option, Settings.Global
`override_desktop_mode_features` (the
`DEVELOPMENT_OVERRIDE_DESKTOP_MODE_FEATURES` constant of
frameworks/base/core/java/android/provider/Settings.java): `1` is
`OVERRIDE_ON` and `0` is `OVERRIDE_OFF` in
`DesktopModeFlags.ToggleOverride`
(frameworks/base/core/java/android/window/DesktopModeFlags.java). Whichever
value the `enable_desktop_windowing_mode` flag carries in the release
configuration, the toggle forces it in both directions
(`DesktopModeFlags.getToggleOverride`), so the two profiles do not depend on
it. The tile app is platform-signed, so it holds the signature permissions
`WRITE_SECURE_SETTINGS` (the setting) without asking for anything at run time.

The static resource overlay `DockDesktopOverlay` turns the two support bools
of frameworks/base/core/res/res/values/config.xml on (`config_isDesktopModeSupported`
line 7761 and `config_isDesktopModeDevOptionSupported` line 7764, both false
upstream), which makes
`DesktopModeHelper.isDesktopModeEnabledByDevOption`
(services/core/java/com/android/server/wm/DesktopModeHelper.java) reachable:
that is the branch the setting drives. `config_canInternalDisplayHostDesktops`
is deliberately left at its upstream false value: the internal display does
not host desktop sessions, the desktop lives on the connected display.

The tile shows the profile: it renders STATE_ACTIVE with the label "Desktop"
when the setting is `1`, STATE_INACTIVE "Console" otherwise (an unset or
unreadable setting is the console); it updates after every QS callback, and a
click toggles the profile even before QS binds the tile.

One step in a caller's workflow:

```yaml
      - name: Add the dock extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: dock
          tree: ${{ github.workspace }}/lineage
```

Or from the command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module dock
```

## What it adds to a tree

`vendor/extra/dock/` (a copy of `overlay/`): the `DockTile` app
(system_ext, platform-signed, no launcher icon, its tile service exported with
the `BIND_QUICK_SETTINGS_TILE` permission) and the static
`DockDesktopOverlay` on the `android` package.

## Behaviour limits, verified in the sources

- The profile applies at the next boot: the flag and toggle caches of
  `DesktopModeFlags` and `DesktopExperienceFlags` are initialized once per
  process ("needs to be refreshed only on reboots" in both files), and the
  shell side of the desktop environment reads them when SystemUI starts. The
  tile switches the value; the desktop session itself comes up after a reboot.
- The two `show_*_dev_option` flags of the
  `lse_desktop_experience` namespace must be true in the release
  configuration; both read true on a LineageOS 24.0 device
  (`device_config list lse_desktop_experience`),
  and the desktop experience developer option of Settings then writes the same
  key the tile writes.
- No per-display taskbar behaviour is changed: the connected-display taskbar
  rides on the `enable_taskbar_connected_displays` flag, global to the
  device, and no per-display hide resource is verified upstream.
- A console home driven by the D-pad is an app, not a flag: no home app is
  shipped in this module.

## Conflicts to check on your device

- The static overlay forces the two support bools to true. A device tree or
  ROM that deliberately sets `config_isDesktopModeSupported` to false (some
  TV and automotive trees) gets it re-enabled: search the tree with
  `grep -rn config_isDesktopModeSupported device vendor` and do not install
  the module where the restriction is intentional. A static overlay of the
  same resources with a higher priority wins over this module.
- A product that signs its apps with other keys must build the tile with its
  own platform certificate: `certificate: "platform"` resolves per tree.

## Tests

`bash modules/dock/tests/test.sh` (JDK required) runs the profile logic and
the tile service on the host JVM (the platform API stubbed under
`tests/stubs`: reading renders the state, clicking writes the other value,
an unset setting and a missing tile are safe), then checks the packaging
contract: the Soong modules, the manifest contract of the tile, the two bool
overrides of the static overlay (and the resources deliberately not
overridden), the product wiring, and that the README names the setting the
code writes.

## Not verified

No Soong build, no boot and no device observation: compilation against the
real platform API, the tile in the Quick Settings shade, the profile switch
and the desktop session on a connected display are unproven.
