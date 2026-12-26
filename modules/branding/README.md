# Branding: a template module of the caller's own branding

An asset module: it installs no source, carries no patch and bakes in nothing.
The caller gives its content through the options of the `uses=` step (the
composite action) or of `tools/use_linux_android.py`; what is not given stays
upstream, and a later apply without an option takes that part back off.

## Options

| Option | What it holds | Meaning |
| --- | --- | --- |
| `bootanimation` | a file | An optional boot animation: a zip holding a `desc.txt`. It is copied to `vendor/extra/<module>/bootanimation.zip` and the board block sets `TARGET_BOOTANIMATION` to it, the variable the LineageOS build reads for `product/media/bootanimation.zip`. A file that is not such a zip is refused. |
| `recovery-images` | a directory | An optional directory of recovery pictures, laid out as `res-<density>/<picture>.png`, the layout `bootable/recovery` itself ships (one `prebuilt_res` module per density, so no overlay can change them). Each picture replaces the upstream picture at `res-<density>/images/<picture>.png`; a picture without an upstream counterpart is refused, and the upstream pictures are used again when the option goes. |
| `recovery-colors` | a text | Optional colour codes of the recovery UI, `NAME=RRGGBB` pairs separated by spaces or commas. `NAME` is a `case` label of `ScreenRecoveryUI::SetColor` in `bootable/recovery/recovery_ui/screen_ui.cpp` (for example `HEADER`, `MENU_BG`, `MENU_SEL_BG`, `SCROLLBAR`). The rewrite changes the colour outside the fastbootd branch of each case and keeps the fastbootd colour, the other cases, and the alpha of a plain tuple; a case the file does not carry is refused. |

Each case of the upstream switch (`lineage-24.0`): `BATTERY_LOW`, `INFO`,
`HEADER`, `MENU`, `MENU_BG`, `MENU_SEL_BG`, `SCROLLBAR`, `MENU_SEL_BG_ACTIVE`,
`MENU_SEL_FG`, `LOG`, `TEXT_FILL`. The recovery of the tree stays at the
revision the caller synced: the rewrite reads its `SetColor` and refuses an
unknown case, so a moved recovery stops loudly instead of silently doing nothing.

| `diagnostics` | a directory | An optional directory of the caller's patches, one subdirectory per tree-relative repository path each holding `.patch` files (the setup wizard's diagnostics and telemetry steps are the usual target). apply first restores the files a previous run recorded in `vendor/extra/<module>/diagnostics.state`, then applies every patch with git apply; a patch that no longer applies stops the apply. A later apply without the option checks those files out again. |
## One step

```yaml
      - name: Add the branding
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: branding
          tree: ${{ github.workspace }}/lineage
          bootanimation: ${{ github.workspace }}/branding/bootanimation.zip
          recovery-images: ${{ github.workspace }}/branding/recovery
          recovery-colors: HEADER=#f2d974, MENU_BG=#141c45, MENU_SEL_BG=#3d56c4
```

The reusable workflow `integrate.yml` takes the same three inputs. A relative
path there names a file of the caller's repository, which the workflow checks
out; an absolute path names a file of the runner. With `engine` `podman` or
`docker` the given files are mounted read-only into the container.

From the command line:

```sh
python3 tools/use_linux_android.py --tree /path/to/lineage --stack . \
    --module branding \
    --bootanimation branding/bootanimation.zip \
    --recovery-images branding/recovery \
    --recovery-colors "HEADER=#f2d974 MENU_BG=#141c45"
```

`tools/integrate.py apply --module branding --bootanimation ... --recovery-images ... `
`--recovery-colors ...` does the same on an already-synced tree, and
`tools/integrate.py verify --module branding` with the same options checks it:
a given option must be in the tree, an option left out must not be. verify
never talks to a device and needs no build.

## What the module does not do

- It writes nothing device-specific: no device name, no vendor colour, no
  picture of its own.
- It touches no other file of the recovery: `led` services or framework pieces
  stay where the caller or another module puts them.
- It is not applied twice in one tree: `repo` reads one local manifest per
  module name, so install `linux` alongside it with its own step.
- It owns `recovery_ui/screen_ui.cpp` and `res-*` of the recovery: each apply
  first restores them from the checkout, so local edits there are discarded.
- Before a full `repo sync`, re-run apply with no option: that restores the
  recovery, which `repo sync` cannot update while it carries changes.
