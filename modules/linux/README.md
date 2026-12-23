# Linux extension module

The Linux application stack for a LineageOS 24 tree: the PcWayland compositor,
the PcTerminal container daemon (pc-containerd), the zstd it needs and the
container kernel fragment. This is the module the L12/L23 integration installs,
unchanged.

## What it adds to a tree

- `manifest.xml`: the local manifest of the pinned projects (PcWayland,
  PcTerminal, zstd, frameworks/base and the PC Launcher3 at
  `packages/apps/Launcher3`, which replaces the tree's launcher the contract
  names in `replaces`), copied to `.repo/local_manifests/linux.xml`.
- `patches/PcWayland`, `patches/PcTerminal`, `patches/zstd`: the patch sets
  applied to those projects at their pins.
- `patches/Launcher3`: the patch set binding the fork's quickstep to lineage-24.0's
  SystemUI: the CapivaConnect phone panel and the new-desk taskbar actions do
  nothing (`ISystemUiProxy`/`IDesktopMode` of the tree declare no such methods),
  moving a task to a chosen desk moves it to its display's desk
  (`moveToDesktop`), the taskbar dialog stash falls back to the
  `SYSUI_STATE_DIALOG_SHOWING` flag and SystemUI cannot close floating views
  through the launcher any more.
- `patches/frameworks`: every Linux app PcWayland publishes is a launcher entry
  of its own, label and icon included, for any launcher (L48): the entries come
  from the dynamic shortcuts the publisher sends in the
  `org.lineageos.pcwayland.category.LINUX_APP` category, the holder activities
  (`AppsActivity` and the `LinuxApps1..40` aliases) leave the list once an entry
  exists, and an entry launches through its publisher shortcut. No launcher fork
  and no per-launcher code. `frameworks` sits at the lineage-24.0 commit the
  patch was written against; before the first publication the manifest entries
  stand, and the source has `product_modules: false` in the contract: its Soong
  modules are never read and the product fragment installs nothing from it.
- `overlay/BoardConfigExtra.mk`: the board block written to
  `vendor/extra/BoardConfigExtra.mk` (the system_ext sepolicy directory of the
  daemon and the container kernel fragment name).
- `overlay/kernel/container.config`: the kernel fragment copied into the kernel
  configs directory before the build.
- The product fragment `vendor/extra/linux/product.mk`, generated from the
  Android.bp files of the sources by `tools/integrate.py` (frameworks/base
  contributes none).

## One step in a workflow

```yaml
      - name: Add the linux extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: linux
          tree: ${{ github.workspace }}/lineage
```

Or from the command line, on a synced tree:

    python3 tools/use_linux_android.py --tree /path/to/lineage --stack . --module linux

`--module linux` is also the default when the input or option is omitted.

## Tests

The module carries its own tests under `tests/`: `tests/kernel/test.sh`
(kernel fragment and its merge), `tests/l6`, `tests/l7`, `tests/l8`,
`tests/l9`, `tests/l10`, `tests/l11`, `tests/l14`, `tests/l35`, `tests/l44` and the container
definitions `tests/Containerfile.l*`. Run one from the repository root, for
example `bash modules/linux/tests/kernel/test.sh`; CI runs the same scripts.
