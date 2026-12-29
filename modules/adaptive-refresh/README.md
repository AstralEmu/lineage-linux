# adaptive-refresh extension module

Adaptive refresh rate for the panels, with a Settings entry to override it
(owner decision on ticket L41, 2026-12-20: adaptive as phones do, with a
Settings entry to choose). The need is read from what the app itself
declares at runtime and no rate is named anywhere: the module works with any
panel, 60/120 Hz or otherwise.

## Behaviour

- the `adaptive-refresh` service (init, long-running, shell domain, like
  `defaults-settings`) decides every 5 s, only while the device is awake;
- `Settings.System peak_refresh_rate`/`min_refresh_rate`, the standard keys
  the platform mode director honours, follow the strongest
  `requestedFrameRate` vote of the window in focus (`dumpsys SurfaceFlinger`):
  a game that asks for the top rate pins it, a video app voting below the
  panel floor gets the full floor-to-ceiling range the platform then adapts
  per content, the home screens pin the lowest rate, several apps in focus or
  no vote at all keep the full range;
- the runtime mode list of the panels (the same list an app gets with
  `Display.getSupportedModes()`, read here from `dumpsys display`) is what
  every decision works from: the rates all the internal panels share are the
  usable ones, and a fixed value the panels do not list is refused with a log
  line instead of being written;
- the Settings entry (`adaptive-refresh-settings`, a platform-signed
  privileged system_ext app listed in the Settings homepage as an
  `EXTRA_SETTINGS` tile, the tile mechanism the ROM verified with its Shizuku
  tile) shows `Automatic` and one row per runtime rate, and writes
  `Settings.System adaptive_refresh_mode` (`auto`, or the rate in Hz);
- the picker follows the system dark mode (`Theme.DeviceDefault.DayNight`,
  no action bar of its own: the stock bar of the unthemed activity overlays
  the content and hid the Automatic row on the console) and its rows read the
  localized strings (`values-fr` shipped; every locale covers exactly the
  default set);
- a fixed value in that key overrides the app logic until the user changes
  it, and an unusable value is refused instead of being applied;
- at first boot the service seeds the key from the `mode` option of the
  contract (default `auto`), once and recorded in `adaptive_refresh_seed`: a
  value already in the key is respected, a bad or unset option is never
  written, exactly as the defaults module treats its options, so a caller
  with `--option mode=120` still yields to the user.

## What it adds to a tree

- `vendor/extra/adaptive-refresh/`: this directory, copied by
  `tools/integrate.py apply` (the module has no sources);
- `vendor/extra/adaptive-refresh/options.conf` from the contract options and
  the caller `--option` values, copied to
  `system_ext/etc/adaptive-refresh/options.conf` by the product fragment;
- the inherit line `$(call inherit-product-if-exists,`
  `vendor/extra/adaptive-refresh/product.mk)` in `vendor/extra/product.mk`;
- `adaptive-refresh-service` (sh_binary, system_ext) and its init service;
- `adaptive-refresh-settings` (android_app, platform-signed, privileged,
  system_ext), no launcher icon, its only entry the Settings tile.

## Setting the values as a caller

The conf is generated, never hand-edited (`verify` flags a hand edit); the
caller sets values with `--option`, repeatable:

```yaml
      - name: Add the adaptive-refresh extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: adaptive-refresh
          tree: ${{ github.workspace }}/lineage
```

Or from the command line:

```sh
python3 tools/integrate.py apply /path/to/tree --module adaptive-refresh \
    --option mode=120
```

## Tests

`bash modules/adaptive-refresh/tests/test.sh` (from the repository root, a
JDK required) runs the service through command shims whose fixtures are
extracts captured live on the Thor console 156ea02 (`dumpsys display`,
`window`, `power`, `SurfaceFlinger` of 2026-12-22), documented mutations
apart; runs the entry logic on the host JVM against the platform stubs;
then checks the packaging contract. The display names the device printed in
its own locale are replaced by their English text in the fixture (the parse
reads no display name).

## Not verified yet

No ROM build and no flash (the task forbids both): the start of the init
service at boot, the shell uid of its settings and dumpsys calls, the
placement of the tile inside the Settings app, and the panel behaviour with
the platform mode director are unobserved. The vote and focus surfaces are
the ones observed on console 156ea02 with the ROM of the capture day; a
SurfaceFlinger dump format change is read as no vote: the full range is
kept and nothing crashes.
