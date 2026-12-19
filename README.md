# Linux Android stack for LineageOS

This repository adds a Linux application stack to a LineageOS 24 tree:

- **PcWayland**: an Android compositor that shows a Wayland/Linux desktop on the
  device (patch set and integration in [contract/interfaces.json](contract/interfaces.json),
  [patches/PcWayland](patches/PcWayland)).
- **PcTerminal / pc-containerd**: the container daemon and its terminal front end
  ([patches/PcTerminal](patches/PcTerminal)).
- **zstd**: exposed to the container daemon ([patches/zstd](patches/zstd)).
- **Kernel fragment**: the namespace, cgroup, Landlock and SysV IPC options the
  container daemon needs ([overlay/kernel/container.config](overlay/kernel/container.config)).
- **Integration tools** under [tools/](tools): the local manifest of the pinned
  sources, the patch applier, the product/board/sepolicy wiring and the checks
  that verify a tree and its built product.

Everything is applied into an existing LineageOS tree by the tooling in this
repository; nothing in the tree is edited by hand.

## Use in your own LineageOS build

Your own LineageOS device tree stays as it is: the integration only adds
`.repo/local_manifests/linux.xml` (the three pinned projects), the patch sets,
the product fragment, the board settings and the kernel fragment. It does not
add any device manifest and does not need the Astraloid overlay.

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
| `sources` | `PcWayland PcTerminal zstd` | Contract sources to integrate |
| `engine` | `host` | `host` runs on the runner; `podman` or `docker` runs inside a container from `image` (for a build done in a container) |
| `image` | `python:3.12` | Container image for `engine` `podman` or `docker` |
| `sync` | `true` | Run `repo sync` for the selected projects; `false` when your tree already has them |
| `verify` | `true` | Run `tools/integrate.py verify` after apply |
| `local_path` | | Existing checkout of this repository on the runner instead of the action's own checkout |
| `repository` | the action's repository | Another fork of this repository |
| `ref` | the action's ref | Another branch, tag or commit of this repository |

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

Inputs: `device` (required), `branch`, `variant`, `sources`, `manifest_url`,
`tree` (path of the tree, default `lineage`), `build` (default `false`),
`runs_on` (JSON list of runner labels, default `["self-hosted","linux","x64"]`),
`stack_repository` and `stack_ref` (where this repository is taken from).

### From the command line

The same tool runs locally on an existing synced tree:

```sh
python3 tools/use_linux_android.py --tree /path/to/lineage --stack .
```

It restores earlier patches of the selected sources, writes the local manifest,
syncs those projects, runs `tools/integrate.py apply` and then
`tools/integrate.py verify`. See `tools/use_linux_android.py --help` and
`tools/integrate.py --help`.

## Repository layout

- `contract/interfaces.json`: the pinned sources and the interfaces checked
  between them.
- `manifests/`: the Thor device manifest (`device.xml`) and the generated
  local manifest of the pinned sources (`linux.xml`).
- `patches/`: one patch set per source.
- `overlay/kernel/container.config`: the kernel configuration fragment.
- `tools/`: the manifest generator, the patch applier, the integration tool,
  the pure-tree restore, the cleanup helper and the checks.
- `.github/actions/linux-android/`: the composite action for an existing
  workflow.
- `.github/workflows/integrate.yml`: the reusable workflow; `build.yml` builds
  the ROM of this repository (standalone or with the Astraloid overlay).
- `tests/`: offline unit tests run by `python3 -m unittest discover -s tests -p 'test_*.py'`.

## License

Apache-2.0 for the files of this repository (SPDX headers); the upstream
projects keep their own licenses.
