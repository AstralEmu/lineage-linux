# Linux Android stack for LineageOS

This repository adds Linux extension modules to a LineageOS 24 tree. The first
module, [modules/linux](modules/linux/README.md), is a Linux application stack:

- **PcWayland**: an Android compositor that shows a Wayland/Linux desktop on the
  device (patch set and integration in [contract/interfaces.json](contract/interfaces.json),
  [modules/linux/patches/PcWayland](modules/linux/patches/PcWayland)).
- **PcTerminal / pc-containerd**: the container daemon and its terminal front end
  ([modules/linux/patches/PcTerminal](modules/linux/patches/PcTerminal)).
- **zstd**: exposed to the container daemon ([modules/linux/patches/zstd](modules/linux/patches/zstd)).
- **Kernel fragment**: the namespace, cgroup, Landlock and SysV IPC options the
  container daemon needs ([modules/linux/overlay/kernel/container.config](modules/linux/overlay/kernel/container.config)).
- **Integration tools** under [tools/](tools): the local manifest of the pinned
  sources, the patch applier, the product/board/sepolicy wiring and the checks
  that verify a tree and its built product.

Everything is applied into an existing LineageOS tree by the tooling in this
repository; nothing in the tree is edited by hand. Each extension module is
installed on its own; see [Extension modules](#extension-modules).

## Use in your own LineageOS build

Your own LineageOS device tree stays as it is: the integration only adds the
files of the chosen module: its local manifest
`.repo/local_manifests/<module>.xml` (for `linux`, the three pinned projects),
its patch sets, its product fragment, its board settings and its kernel
fragment. It does not add any device manifest and does not need the Astraloid
overlay.

It also works on any AOSP-based custom ROM, not only LineageOS. `tools/integrate.py`
looks for `vendor/extra/product.mk` in the `vendor/*/config` makefiles and in the
device product makefile listed by `device/*/*/AndroidProducts.mk`; when none
already includes it (as LineageOS does in `vendor/lineage/config/common.mk`), it
appends a marked block with
`$(call inherit-product-if-exists, vendor/extra/product.mk)` to that device
product makefile, leaving the rest of the file and of the tree untouched. When a
tree carries several devices, pass `--device <codename>` to `apply` and
`verify` (or set `ASTRALOID_DEVICE`); when no device product makefile is found,
the command stops and asks for the inherit line to be added by hand.

Requirements on the runner: `repo`, `git` and `python3`. The sync of the
selected projects and the build need the usual LineageOS environment.

### One step in an existing workflow (composite action)

Add this step after your `repo sync` and before the build step of your
LineageOS workflow:

```yaml
      - name: Add the Linux Android stack
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          tree: ${{ github.workspace }}/lineage
```

The action checks out this repository, writes the local manifest of the chosen
sources, runs `repo sync` for those projects, applies the patches and the
product/board/sepolicy wiring, and verifies the tree. Inputs:

| Input | Default | Meaning |
| --- | --- | --- |
| `tree` | (required) | Path of your synced LineageOS tree (it must hold `.repo`) |
| `module` | `linux` | Extension module to install (declared under `modules` in `contract/interfaces.json`) |
| `sources` | (the module's sources) | Contract sources to integrate; names a subset of the module's sources |
| `engine` | `host` | `host` runs on the runner; `podman` or `docker` runs inside a container from `image` (for a build done in a container) |
| `image` | `python:3.12` | Container image for `engine` `podman` or `docker` |
| `sync` | `true` | Run `repo sync` for the selected projects; `false` when your tree already has them |
| `verify` | `true` | Run `tools/integrate.py verify` after apply |
| `local_path` | | Existing checkout of this repository on the runner instead of the action's own checkout |
| `repository` | the action's repository | Another fork of this repository |
| `ref` | the action's ref | Another branch, tag or commit of this repository |
| `bootanimation` |  | Optional file of a boot animation (a zip with a `desc.txt`) to install as `TARGET_BOOTANIMATION`; empty adds none |
| `recovery-images` |  | Optional directory of recovery pictures (`res-<density>/<picture>.png`) replacing the upstream ones; empty keeps the upstream pictures |
| `recovery-colors` |  | Optional colours of the recovery UI, `NAME=RRGGBB` pairs (NAME is a `UIElement` case of `SetColor`); empty keeps the upstream colours |

### Full job (reusable workflow)

If your repository has no LineageOS workflow yet, call
`.github/workflows/integrate.yml` (a reusable workflow, `on: workflow_call`). The job initializes the LineageOS tree (if
needed), syncs it, fetches your device tree through LineageOS roomservice
(`breakfast`), adds the Linux Android stack and, with `build: true`, builds the
ROM and uploads the zip:

```yaml
jobs:
  linux-android:
    uses: AstralEmu/lineage-linux/.github/workflows/integrate.yml@flow
    with:
      device: your_device
      branch: lineage-24.0
      variant: userdebug
      build: true
```

Inputs: `device` (required), `branch`, `variant`, `module`, `sources`, `manifest_url`,
`tree` (path of the tree, default `lineage`), `build` (default `false`),
`runs_on` (JSON list of runner labels, default `["self-hosted","linux","x64"]`),
`stack_repository` and `stack_ref` (where this repository is taken from). The optional
`bootanimation`, `recovery-images` and `recovery-colors` brand the boot animation and
the recovery of the tree (the asset modules, such as `branding`)

### From the command line

The same tool runs locally on an existing synced tree:

```sh
python3 tools/use_linux_android.py --tree /path/to/lineage --stack .
```

It restores earlier patches of the selected sources, writes the local manifest,
syncs those projects, runs `tools/integrate.py apply` and then
`tools/integrate.py verify`. Without `--module`, the default module `linux` is
installed; `--sources` restricts the module to some of its sources. See
`tools/use_linux_android.py --help` and `tools/integrate.py --help`.

## Extension modules

The repository is a set of extension modules. Each module is self-contained
under `modules/<name>/`:

- `manifest.xml`: the local manifest fragment of its pinned projects
  (generated by `tools/local_manifest.py`);
- `patches/<source>/`: the patch sets it applies to its sources, in file-name
  order;
- `overlay/`: the files and snippets it adds to the tree (`BoardConfigExtra.mk`
  is the board contribution, `kernel/<name>.config` the kernel fragment);
- `tests/`: the offline tests of the module;
- `README.md`: what the module installs and the one step that adds it.

`contract/interfaces.json` declares every module under `modules`: its `name`,
`description`, `sources`, `patches` directory and `files`. The shared core at the
top stays common to all modules: `tools/` (including `tools/module_registry.py`, which
reads the declaration), `contract/interfaces.json`, the composite action
`.github/actions/linux-android` and the reusable workflow
`.github/workflows/integrate.yml`.

Adding a module for a maintainer:

1. Create `modules/<name>/` with `manifest.xml` (run `tools/local_manifest.py
   --module <name>`), `patches/<source>/` for the sources it patches,
   `overlay/`, `tests/` and a `README.md`.
2. Declare it in the `modules` list of `contract/interfaces.json` with its
   name, description, sources, `modules/<name>/patches` directory and files (an asset module declares an empty `sources` and carries no `patches`)
3. Run `python3 tools/module_registry.py check` and the module tests.

One step per module in a caller's workflow: the `module` input picks the module
the action or workflow installs. Only that module's manifest, patches, product
fragment, board block and kernel fragment are written.

```yaml
      - name: Add the linux extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          module: linux
          tree: ${{ github.workspace }}/lineage
```

With `module` left out, `linux` is installed, as before.

An asset module (empty `sources`) pins no project and carries no patch set:
`branding` installs only what the caller gives it - the optional boot
animation, the optional recovery pictures and the recovery colour codes:

```yaml
      - name: Add the branding
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          module: branding
          tree: ${{ github.workspace }}/lineage
          bootanimation: ${{ github.workspace }}/branding/bootanimation.zip
          recovery-images: ${{ github.workspace }}/branding/recovery
          recovery-colors: HEADER=#f2d974, MENU_BG=#141c45
```

Whatever is left out (or dropped from a later call) leaves the upstream files
of the tree in place. `modules/branding/README.md` holds the formats and the
list of the colour cases.

## Repository layout

- `contract/interfaces.json`: the pinned sources, the declared modules and the
  interfaces checked between them.
- `modules/`: one directory per extension module; `modules/linux/` is the
  Linux application stack and `modules/branding/` the branding template.
- `manifests/device.xml`: the Thor device manifest.
- `tools/`: the module and manifest generators, the patch applier, the
  integration tool, the pure-tree restore, the cleanup helper and the checks.
- `.github/actions/linux-android/`: the composite action for an existing
  workflow.
- `.github/workflows/integrate.yml`: the reusable workflow; `build.yml` builds
  the ROM of this repository (standalone or with the Astraloid overlay).
- `tests/`: offline unit tests run by `python3 -m unittest discover -s tests -p 'test_*.py'`.

## License

Apache-2.0 for the files of this repository (SPDX headers); the upstream
projects keep their own licenses.
