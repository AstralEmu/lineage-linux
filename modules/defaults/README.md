# Defaults extension module

First-boot defaults on a LineageOS/AOSP tree through standard Android settings
keys (owner order 2026-12-19 22:40Z: refresh rate or unlock are Android
settings, never imposed or configured by the Thor Assistant). The module is
the generic part of the ROM's parity defaults (the parity settings steps
and the swappiness helper), with none of the Thor-specific values: no
screensaver RRO (the dreams defaults name the Thor dreams service) and no
debloat list (not a settings key, no caller-configurable value).

## What it adds to a tree

- `vendor/extra/defaults/`: this directory, copied by `tools/integrate.py apply`
  (the module has no sources, so `apply` copies its `overlay/` files);
- `vendor/extra/defaults/options.conf`: written by `apply` from the options of
  the contract and the caller's `--option` values, copied to
  `etc/defaults/options.conf` of both system_ext (settings steps) and vendor
  (swappiness helper) by the product fragment;
- the inherit line `$(call inherit-product-if-exists,
  vendor/extra/defaults/product.mk)` in `vendor/extra/product.mk`, written by
  `apply`;
- `defaults-settings` (`sh_binary`, system_ext): the settings steps and their init
  service, run as `shell` (the platform shell domain already holds the
  permissions of these commands, like the parity service of the ROM);
- `defaults-swappiness` (`vendor` init files copied by the product fragment):
  writes `vm.swappiness` as root, triggered on `boot_completed` and in charger
  mode (the triggers of the vendor kernel-post-boot). An `init.svc.*` property
  change never dispatches property-trigger actions, and the service status is
  a platform-private type the helper's domain is refused to read, so the
  helper polls the vendor's completion signal `vendor.post_boot.parsed` (set
  after the vendor script's own swappiness and governor writes) first and
  keeps the bounded 120 s wait on the kernel-post-boot state as the fallback
  for trees without that property: on time out the value stays untouched
  (tk-ef0a60).

## The keys

| Option (conf key) | Standard mechanism | Default |
| --- | --- | --- |
| `screen_off_timeout` | `settings put system screen_off_timeout` (ms) | 300000 |
| `peak_refresh_rate` | `settings put system peak_refresh_rate` (Hz) | unset: the caller sets it |
| `min_refresh_rate` | `settings put system min_refresh_rate` (Hz) | unset: the caller sets it |
| `lockscreen_disabled` | `locksettings set-disabled` | true |
| `ui_night_mode` | `cmd uimode night `<yes|no|auto>` | yes |
| `wifi_scan_throttle_enabled` | `cmd wifi set-scan-throttling-enabled` (root only, its own service) | 0 |
| `vm_swappiness` | root write to `/proc/sys/vm/swappiness` at every boot | 0 |

Every settings step is recorded in a global setting (`defaults_step_<step>`)
only when it succeeded and never runs again: a later choice of the user
stays, a factory reset clears the records with the settings and the defaults
apply again, and a failed step is retried at the next boot (the record keys
follow the parity script of the ROM). A value the script cannot validate (a
timeout that is not a number, a night mode outside yes/no/auto and so on)
keeps failing loudly instead of writing garbage. A step whose option carries
no value in the conf (`peak_refresh_rate=` alone) is skipped with a log line
instead: nothing is written and nothing is recorded, so a caller that sets the
value later sees it applied at the next boot (the refresh-rate options are
unset by default: the 120 Hz of the Thor panel are device values, not
defaults of a generic module). `vm_swappiness` is a
sysctl, not a settings key: it is re-written every boot (the sysctl resets at
every boot), skipped with a log line when the conf carries no value or the
node is read-only.

## Setting the values as a caller

The conf is generated, never hand-edited (`verify` flags a hand edit).
The caller sets values with `--option`, repeatable:

````sh
python3 tools/integrate.py apply /path/to/tree --module defaults \
    --option peak_refresh_rate=144 --option lockscreen_disabled=false
````

A value already in the tree conf wins over the declared default, so a re-run
without `--option` keeps what the caller chose. Through the composite action,
the space-separated list goes to the `module_options` input; the reusable
workflow carries the same `module_options` input. Unknown or empty keys are
refused at `apply` and flagged by `verify`.

## One step in a workflow

The composite action, after `repo sync` and before the build. The value of
`module_options` below is the space-separated KEY=VALUE list of the contract
defaults; the two refresh-rate keys are unset by default and the caller adds
them (`peak_refresh_rate=144 min_refresh_rate=60`) when the panel is known:

```yaml
      - name: Set the first-boot defaults
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: defaults
          tree: ${{ github.workspace }}/lineage
          module_options: 'screen_off_timeout=300000 lockscreen_disabled=true ui_night_mode=yes wifi_scan_throttle_enabled=0 vm_swappiness=0'
```

The same keys reach the reusable workflow as its `module_options` input, or
`--option` on the command line as the section below shows.

## Tests

`bash modules/defaults/tests/test.sh` (run from the repository root) proves the
runtime behaviour with command shims: every step applies its conf value once,
a second run keeps the applied values, a user choice pre-recorded is kept, an
invalid value fails the step without being written, and the swappiness helper
writes the configured value or skips cleanly without one and on a read-only
node. The integration tests of the module shape live in `tests/test_defaults_module.py`
of the repository.

## Not verified yet

A ROM build with this module and its boot. The apply/verify side is proven
against a fake tree, the runtime side against the command shims and by running
the two scripts by hand on an AYN Thor (Android 17, 2026-12-20): the six
settings steps applied, a second run kept a user choice and the swappiness
helper wrote its value. On ROM cfaedd4 the helper's read of
`init.svc.kernel-post-boot` was refused by the enforcing policy (avc,
permissive=0, tk-ef0a60) and the write was skipped; the helper now polls
`vendor.post_boot.parsed` first, which its domain reads (runcon-proven on
cfaedd4). A boot run through the new signal is not proven yet: it needs a
ROM build.
