# adaptive-refresh extension module

Adaptive refresh rate for the panels, chosen from Settings &gt; Display (owner
decisions on ticket L41, 2026-12-20: adaptive as phones do; 2026-12-30,
newest: the separate picker screen is dropped, and the existing Smooth Display
switch of Display is where the user chooses). The need is read from what the
app itself declares at runtime and no rate is named anywhere: the module works
with any panel, 60/120 Hz or otherwise.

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
- the Smooth Display preference of Settings &gt; Display
  (`peak_refresh_rate`, "Affichage fluide"), which the module patches from the
  upstream switch into a platform modal single-choice dialog (androidx
  `ListPreference`, the dialog the max/min rate lists of the same page open),
  offers `Automatic` first then one choice per full-Hz rate
  `Display.getSupportedModes()` reports, ascending, and writes
  `Settings.System adaptive_refresh_mode` (`auto`, or the rate in Hz); the
  summary names the current choice and the `Automatic` label is translated
  (English and French), while no rate is named in the source, so any panel
  works;
- a fixed value in that key overrides the app logic until the user changes
  it, and an unusable value is refused instead of being applied;
- at first boot the service seeds the key from the `mode` option of the
  contract (default `auto`), once and recorded in `adaptive_refresh_seed`: a
  value already in the key is respected, a bad or unset option is never
  written, exactly as the defaults module treats its options, so a caller
  with `--option mode=120` still yields to the user.

## What it adds to a tree

- `vendor/extra/adaptive-refresh/`: this directory, copied by
  `tools/integrate.py apply`; `packages/apps/Settings` is a pinned contract
  source whose checkout carries the patch
  `patches/Settings/0001-smooth-display-single-choice-dialog.patch`, applied
  by the build and verified against the pin;
- `vendor/extra/adaptive-refresh/options.conf` from the contract options and
  the caller `--option` values, copied to
  `system_ext/etc/adaptive-refresh/options.conf` by the product fragment;
- the inherit line `$(call inherit-product-if-exists,`
  `vendor/extra/adaptive-refresh/product.mk)` in `vendor/extra/product.mk`;
- `adaptive-refresh-service` (sh_binary, system_ext) and its init service;
- no separate Settings entry app: the dialog lives in the patched Settings
  itself (the upstream switch controller and its Kotlin metadata variant stay
  in the tree; this product serves the dialog controller from
  `display_settings.xml`).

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

`bash modules/adaptive-refresh/tests/test.sh` (from the repository root) runs
the service through command shims whose fixtures are extracts captured live on
the Thor console 156ea02 (`dumpsys display`, `window`, `power`,
`SurfaceFlinger` of 2026-12-22), documented mutations apart; then checks the
patched Settings packaging: the entry app tree and its host JVM harness are
gone, the patch exists, refuses to name a rate in its added lines, and is
declared against the pinned `packages/apps/Settings` commit, which on a host
that names its synced tree with `LINUX_TREE` it applies to. The display names the device printed
in its own locale are replaced by their English text in the fixture (the
parse reads no display name).

## Not verified yet

No ROM build and no flash (the tasks forbid both): the start of the init
service at boot, the shell uid of its settings and dumpsys calls, and the
panel behaviour with the platform mode director are unobserved. The dialog is
Java of the patched Settings app: its Soong build and its look on the fr-FR
console (modal dark dialog, Automatic first, current choice as summary) wait
for the next ROM or a Settings-only push. The vote and focus surfaces are
the ones observed on console 156ea02 with the ROM of the capture day; a
SurfaceFlinger dump format change is read as no vote: the full range is
kept and nothing crashes.
