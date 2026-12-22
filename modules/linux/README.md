# Linux extension module

The Linux application stack for a LineageOS 24 tree: the PcWayland compositor,
the PcTerminal container daemon (pc-containerd), the zstd it needs and the
container kernel fragment. This is the module the L12/L23 integration installs,
unchanged.

## What it adds to a tree

- `manifest.xml`: the local manifest of the pinned projects (PcWayland,
  PcTerminal, zstd and the PC Launcher3 at `packages/apps/Launcher3`, which
  replaces the tree's launcher the contract names in `replaces`), copied to
  `.repo/local_manifests/linux.xml`.
- `patches/PcWayland`, `patches/PcTerminal`, `patches/zstd`: the patch sets
  applied to those projects at their pins. The PcTerminal set ends with
  `0007-containerd-policy-moves-to-the-platform.patch`, which empties the
  system_ext declaration of the pc_containerd domain (the platform policy
  owns it now).
- `platform-patches/`: the patches applied to the tree's `system/sepolicy` by
  `tools/platform_patches.py` (applied at integration, undone before every
  sync). `0001-pc-containerd-enforcing-policy.patch` declares the runtime
  domain of pc-containerd in platform private policy and carries the five
  targeted neverallow lines of the enforcing policy (L18); raw block device
  access stays refused and every allow rule names its evidence in a comment.
- `patches/Launcher3`: the patch set binding the fork's quickstep to lineage-24.0's
  SystemUI: the CapivaConnect phone panel and the new-desk taskbar actions do
  nothing (`ISystemUiProxy`/`IDesktopMode` of the tree declare no such methods),
  moving a task to a chosen desk moves it to its display's desk
  (`moveToDesktop`), the taskbar dialog stash falls back to the
  `SYSUI_STATE_DIALOG_SHOWING` flag and SystemUI cannot close floating views
  through the launcher any more.
- `overlay/BoardConfigExtra.mk`: the board block written to
  `vendor/extra/BoardConfigExtra.mk` (the system_ext sepolicy directory of the
  daemon and the container kernel fragment name).
- `overlay/kernel/container.config`: the kernel fragment copied into the kernel
  configs directory before the build.
- The product fragment `vendor/extra/linux/product.mk`, generated from the
  Android.bp files of the sources by `tools/integrate.py`.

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
`tests/l9`, `tests/l10`, `tests/l11`, `tests/l14`, `tests/l35`,
`tests/l18` (SELinux: the enforcing policy of pc-containerd, its five targeted
neverallow exemptions on the platform and the refusal regressions), `tests/l44`
and the container
definitions `tests/Containerfile.l*`. Run one from the repository root, for
example `bash modules/linux/tests/kernel/test.sh`; CI runs the same scripts.
