# Linux Android stack for LineageOS

This repository adds Linux extension modules to a LineageOS 24 tree. The first
module, [modules/linux](modules/linux/README.md), is a Linux application stack:

- **PcWayland**: an Android compositor that shows a Wayland/Linux desktop on the
  device (patch set and integration in [contract/interfaces.json](contract/interfaces.json),
  [modules/linux/patches/PcWayland](modules/linux/patches/PcWayland)).
- **PcTerminal / pc-containerd**: the container daemon and its terminal front end
  ([modules/linux/patches/PcTerminal](modules/linux/patches/PcTerminal)).
- **zstd**: exposed to the container daemon ([modules/linux/patches/zstd](modules/linux/patches/zstd)).
- **Kernel fragment**: the namespace, cgroup, Landlock and IPC-namespace
  options the container daemon needs, through the POSIX message queues and
  never the System V IPC the kernel requirement of the build forbids ([modules/linux/overlay/kernel/container.config](modules/linux/overlay/kernel/container.config)).
- **Integration tools** under [tools/](tools): the local manifest of the pinned
  sources, the patch applier, the product/board/sepolicy wiring and the checks
  that verify a tree and its built product.

The [filesystems module](modules/filesystems/README.md) is the removable-volume
half: btrfs and NTFS3 in the device kernel, the vold mounts (a volume blkid
reports as "ntfs" goes through the in-kernel driver) and the sepolicy type the
NTFS3 superblock is labelled with, applied the same way with `modules:
filesystems`.

Two modules own the choice the owner asked for (ticket L39): the
[container profile](modules/container-profile/README.md) (confined by
default, privileged as a build option the caller passes through
`module_options: container_profile=privileged`, applied by pc-containerd
through the conf the image carries) and the
[pc-hid helper](modules/pc-hid/README.md), a vendor daemon that builds the
USB HID gadget in configfs, takes the USB controller on demand and relays
to `/dev/hidg` the reports the containers send on the `pc-hid` socket.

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
`verify` (or set `DEVICE`); when no device product makefile is found,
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

Pin the action to a full commit sha
(`AstralEmu/lineage-linux/.github/actions/linux-android@<full sha>`), never to
a moving ref: the action runs the tools of this repository on your runner. The
apply and the verify they drive run without your `GITHUB_TOKEN`; only the
`repo sync` of the tools may consume one.

The action checks out this repository, writes the local manifest of the chosen
sources, runs `repo sync` for those projects, applies the patches and the
product/board/sepolicy wiring, and verifies the tree. Inputs:

| Input | Default | Meaning |
| --- | --- | --- |
| `tree` | (required) | Path of your synced LineageOS tree (it must hold `.repo`) |
| `modules` | every declared module | Space-separated extension modules to install; empty installs every module declared in `contract/interfaces.json` |
| `manifest_only` | `false` | Only write the local manifests of the modules and export `LINUX_ANDROID_STACK` and `LINUX_ANDROID_MODULES`; no sync, apply or verify runs |
| `apps` | | JSON object of the store: `sources` (Obtainium export URLs), `apps` (additional apps) and `shizuku` ([modules/apps/README.md](modules/apps/README.md)) |
| `sources` | (the module's sources) | Contract sources to integrate; only with a single module named by `modules` |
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
| `diagnostics` |  | Optional directory of the caller's diagnostics patches, one subdirectory per tree-relative repository path each holding `.patch` files; a patch that no longer applies stops the apply; empty patches nothing |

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

Pin `integrate.yml` to a full commit sha the same way: the job runs the tools
of this repository on your runner.

Inputs: `device` (required), `branch`, `variant`, `modules`, `sources`, `manifest_url`,
`tree` (path of the tree, default `lineage`), `build` (default `false`),
`runs_on` (JSON list of runner labels, default `["self-hosted","linux","x64"]`),
`stack_repository` and `stack_ref` (where this repository is taken from). The optional
`bootanimation`, `recovery-images` and `recovery-colors` brand the boot animation and
the recovery of the tree (the asset modules, such as `branding`); the `diagnostics` input takes a directory of the caller's patches, one subdirectory per tree-relative repository path each holding `.patch` files

### From the command line

The same tool runs locally on an existing synced tree:

```sh
python3 tools/use_linux_android.py --tree /path/to/lineage --stack .
```

It restores earlier patches of the selected sources, writes the local manifest,
syncs those projects, runs `tools/integrate.py apply` and then
`tools/integrate.py verify`. Without `--modules`, every declared module is
installed; `--sources` restricts a single module to some of its sources. See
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

A module with a kernel fragment (`linux`, `filesystems`) requires the device
kernel sources in the tree (`TARGET_KERNEL_SOURCE`): `apply` copies the fragment
into `arch/<arch>/configs` of that source, and a tree without them is refused
there.

Adding a module for a maintainer:

1. Create `modules/<name>/` with `manifest.xml` (run `tools/local_manifest.py
   --module <name>`), `patches/<source>/` for the sources it patches,
   `overlay/`, `tests/` and a `README.md`.
2. Declare it in the `modules` list of `contract/interfaces.json` with its
   name, description, sources, `modules/<name>/patches` directory and files (an asset module declares an empty `sources` and carries no `patches`)
3. Run `python3 tools/module_registry.py check` and the module tests.

A module without sources (nothing pinned, no patch set) declares `sources:
[]` only, with no `patches` key and at most an `options` object (one
`{description, default}` per key): `apply` copies its `modules/<name>/overlay/`
tree files to `vendor/extra/<name>/` and renders its options into
`vendor/extra/<name>/options.conf`. A generator module keeps the same shape
plus a `generator` key whose supply runs at every apply: `pc-image` resolves
the container image into the tree (`tools/pc_image.py`), `apps` fetches its
pinned apps. The caller fills the values with
`--option KEY=VALUE` (repeatable), or the `module_options` input of the
action and the workflow; a value already in the conf wins over the declared
default, so a re-run without `--option` keeps it. The `defaults` module is
one of these: first-boot defaults through standard Android settings keys.
The `dock` module is another one: a Quick Settings tile choosing between the
desktop windowing profile and the plain console behaviour of a docked device.

One step per module in a caller's workflow: the `modules` input picks the modules
the action or workflow installs. Only that module's manifest, patches, product
fragment, board block and kernel fragment are written.

```yaml
      - name: Add the linux extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: linux
          tree: ${{ github.workspace }}/lineage
```

With `modules` left out, every declared module is installed.

An asset module (empty `sources`) pins no project and carries no patch set:
`branding` installs only what the caller gives it - the optional boot
animation, the optional recovery pictures and the recovery colour codes:

```yaml
      - name: Add the branding
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: branding
          tree: ${{ github.workspace }}/lineage
          bootanimation: ${{ github.workspace }}/branding/bootanimation.zip
          recovery-images: ${{ github.workspace }}/branding/recovery
          recovery-colors: HEADER=#f2d974, MENU_BG=#141c45
```

Whatever is left out (or dropped from a later call) leaves the upstream files
of the tree in place. `modules/branding/README.md` holds the formats and the
list of the colour cases.

## The container image (L36)

`pc-containerd` extracts a rootfs from a `rootfs.tar.xz` (PcTerminal `ImageIndex.kt`), and
images.linuxcontainers.org serves no postmarketOS, so `image/build-image.sh` assembles the
image: a postmarketOS/Alpine release channel with systemd as init, musl for aarch64, Discover
(apk backend) as the Linux app store with Flatpak behind it (L60), and the extra apk
repository of this project already in `/etc/apk/repositories`. No PackageKit is part of it:
no packagekit* package is served by pmOS v26.12 or Alpine v3.25 (grepped 2026-12-22), the
app store reads apk directly through `discover-backend-apk`, and no Steam package is
preinstalled (L15). No Debian image is built and no second distribution is carried:
this rootfs is the one the container runs.

### apk first, Flatpak as the fallback (L60)

Discover 6.8.4 merges no source: one AppStream identity served by two backends appears as
two tiles, and the flatpak backend builds its catalog from an AppStream pool over the
metadata flatpak materializes per remote (`FlatpakBackend::createPool`). The image
therefore records the Flathub remote at build time (the flatpak of the rootfs runs
`remote-add` in a chroot of the image; `--flatpak-remote-url` overrides the default
`https://dl.flathub.org/repo/flathub.flatpakrepo`) and ships `image/apk-first-filter.sh`,
enabled at boot (`apk-first-filter.service`) and on every appstream refresh
(`apk-first-filter.path`): the applications the apk sources already serve leave Flathub,
in the filter file `flatpak remote-modify --filter` records (the client refuses them) and
in the materialized appstream files (the pool Discover reads). The identities come from the
appstream catalog URLs of `alpine-appstream-data.json`, the file `discover-backend-apk`
reads, gated by the package indexes of `/etc/apk/repositories` — the project apk
repository takes part, and a catalog entry whose package an index no longer serves filters
nothing. What the apk sources do not serve stays on Flathub. **Unverified** on a device (tk
note L60 holds the commands): the image build and its tests prove the configuration and the
filter logic; the result in Discover, bubblewrap user namespaces, a Flatpak launch reaching
the Android launcher and the GPU verdict of Adreno stay console proofs.

The assembly runs in a real aarch64 VM (`qemu-system-aarch64`, the Alpine netboot system of the
paired Alpine release): every package script and systemd preset of the target executes natively,
and the host needs no binfmt_misc entry and no privileged container. The packages come from the
pmOS release channel and Alpine mirrors that `pmaports/channels.cfg` pairs; the pmOS key is read
from the channel branch of pmaports. The host compresses the streamed tar and writes:

    out/pc-image/meta/1.0/index-system          (lines: distro;release;arch;variant;serial;path)
    out/pc-image/images/postmarketos/<rel>/arm64/default/<serial>/{rootfs.tar.xz,SHA256SUMS}
    out/pc-image/image-manifest.txt              (channel, Alpine pairing, serial, key, pkgs)

The extra apk repository line is enabled only when its index is reachable and its key was given
(`--apk-repo-key URL`); otherwise it stays a comment that apk skips, and the manifest records it.

    bash image/build-image.sh                   # newest channel that answers (floor v25.06)
    bash image/verify-image.sh <image dir>      # the contract check, also run by the build
    bash tests/l36/test.sh                      # static, unit, red and end-to-end tests
    bash tests/l38/test.sh                      # the app store guard: discover, its apk backend, flatpak behind, no steam

`modules/linux/patches/PcTerminal/0013-pc-containerd-postmarketos-base-packages.patch`
teaches the daemon to provision the postmarketOS image like an Alpine one (apk, PipeWire): without
it a first-boot container would install no sound or graphics stack. The daemon patch set
(`modules/linux/patches`) is what a ROM build applies to the pinned daemon, so it carries the
postmarketOS profile, the Vulkan stack the containers install (L55), and the
embedded-image provisioning (0013 and 0012).

The Adreno GPU of the console reaches the containers: `pc-containerd` bind-mounts
`/dev/kgsl-3d0` next to the other host devices
(`modules/linux/patches/PcTerminal/0016-containerd-kgsl-host-device.patch`, an optional
node, and the mount plan of the daemon is only as wide as the node list), the platform
policy of the daemon grants the node the Vulkan driver opens
(`modules/linux/platform-patches/0003-pc-containerd-gpu-device.patch`), and the pmOS
profile installs `vulkan-loader`, `vulkan-tools` and the `turnip-kgsl` driver package of
the project apk repository (0017 and above; the image adds the two distro packages and the
driver when that repository is enabled). The driver is a package of the project apk
repository because Alpine's `mesa-vulkan-freedreno` 26.3.2 (v3.25, read from the package
2026-12-27) is built with `-Dfreedreno-kmds=msm,virtio` and carries no KGSL backend. The recipe
(`apk-repo/turnip-kgsl/APKBUILD`) builds the tip of Mesa's main branch, resolved at build
time by `apk-repo/apkrepo.py` (no version pinned; the package version is the base version plus
`_git` and the commit time), with the full upstream GPU table (A6xx, A7xx, A8xx) and
`-Dfreedreno-kmds=msm,kgsl` (msm stays so that libdrm and the window system integration are
built). The only patch source is the public Banners-Turnip repository, through the reviewed
allow list `apk-repo/turnip-kgsl/banners-patches.list`: each file is fetched at build time,
refused if its SHA-256 is not the reviewed one, and none of its shell scripts runs. The list
holds the per-patch table of the GPUs touched and the kept or dropped verdict (two kept,
`kgsl-drm-node.patch` and the ir3 `barrier_waves_late.py`, neutral for every GPU; the others force
values on every device, are unverified, or rewrite the A8xx table). The power request of the
dropped `apply_mtr_pwr_max.py` is replaced by our own `kgsl-pwr-max.patch`: opt-in with
`TU_KGSL_PWR_MAX=<gpu id>[,<gpu id>...]`, requested only for a GPU whose id is listed, so the default
changes nothing on any device. OpenGL goes through Zink: the daemon sets
`MESA_LOADER_DRIVER_OVERRIDE=zink` in the environment of every program it starts (a terminal, an app
started from the Android launcher, the session helpers) when the host exposes `/dev/kgsl-3d0` and the
container holds the driver's ICD file (`0028-containerd-opengl-through-zink.patch`); without the driver
the container keeps its own OpenGL, and a value the program asks for wins. `/etc/profile.d/turnip-zink.sh`
of the package does the same for login shells. A container made before the apk repository was published
(its repositories file lists it as a comment) enables it at its next start, installs its signing key and
`turnip-kgsl`, and puts the repositories back when anything fails
(`0029-containerd-turnip-for-older-containers.patch`); the key is fetched over https and trusted on first
use, as the image build does. The package
installs `/usr/share/doc/turnip-kgsl/build-report.txt` (Mesa commit, patches applied or
skipped). Not proven: the build on CI and any run on a device.

### pkexec answered by the device credential (L69)

The image installs `polkit` explicitly, and `pkexec` asks the same person as `sudo` (L67):
`/etc/pam.d/polkit-1` is exactly the `pam-sudo` stack (`auth required pam_pc_auth.so`,
`password required pam_deny.so`, a required `session` line), so one Android prompt stands for
one `pkexec`, and no Linux password window exists. The vendor `usr/lib/pam.d/polkit-1`
(`pam_unix`) stays in place: libpam reads `/etc/pam.d` first, and the suite proves it.
`/etc/polkit-1/rules.d/00-pc-auth.rules` (`root:polkitd`, 0640) names the `sudo` group as the
administrators (`addAdminRule`) and answers `AUTH_ADMIN` for `org.freedesktop.policykit.exec`
and for every action whose installed policy default is `auth_admin_keep` or `auth_self_keep`
(the list is read from `usr/share/polkit-1/actions/*.policy` at build time): no cached approval,
never `YES`. The rules of the packages are untouched; the file sorts first because the first
matching rule wins and `/etc/polkit-1/rules.d` is read before `/usr/share/polkit-1/rules.d`.
`image/verify-image.sh` asserts the exact stack, no `pam_unix`/`include`, the file, its owner,
its mode and its sorting position, the coverage of every `*_keep` action, that no other rules
file answers `policykit.exec`, and that `polkit-agent-helper.socket` is not enabled. It also
reports whether `pkttyagent` is in the image (Alpine's polkit 128 ships `/usr/bin/pkttyagent`).
`bash modules/linux/tests/l69/test.sh` runs the real `gen_steps.py` step and the verify mutations,
then a live polkitd in `alpine:3.25` (the polkit of the pmOS v26.12 pairing) with a fixture
user: the computed results, the ordering against a later `YES`, libpam precedence and one broker
request per `pkexec`. Not covered: prompts from graphical applications (a separate design, never
by dropping `not_visible`) and the device itself: console checks stay on the ticket.

## The container shipped in the ROM (L37)

The ROM embeds the image. `.github/workflows/image.yml` assembles it on every channel roll
(push to flow touching `image/**`, a dispatch, weekly) and publishes it as the `pc-image.zip`
asset of the `pc-image` release, its sha256 on the release body. At ROM build time the
`pc-image` module (`tools/pc_image.py`, the module's generator) resolves the youngest release:
the body digest is verified, the single serial inside is verified against its `SHA256SUMS`, and
the archive is recompressed xz to zstd streamed, in the format the daemon's provisioner reads.
It lands in `vendor/extra/pc-image/image` with generated `PRODUCT_COPY_FILES` lines and the
build installs it at `/system_ext/pc-image`, where the daemon provisions it at first boot: the
sums verify again, then one container per user named after the index line's distro, and a
refusal leaves nothing behind. `PC_IMAGE_LOCAL_DIR` points a locally built `out/pc-image`
instead of the releases. Every owner decision holds: Discover is the app store of the image,
the steam package comes from the signed apk repository through Discover and installs at the
user's choice, and the privileged container profile stays a build option of the profile
ticket (L39).

## Repository layout

- `contract/interfaces.json`: the pinned sources, the declared modules and the
  interfaces checked between them.
- `modules/`: one directory per extension module; `modules/linux/` is the
  Linux application stack, [`modules/apps/`](modules/apps/README.md) preinstalls
  a preconfigured Obtainium store (export URLs, additional apps, Shizuku optional), `modules/defaults/` sets the first-boot defaults
  over standard Android settings keys, values chosen by the caller,
  [`modules/adaptive-refresh/`](modules/adaptive-refresh/README.md) bounds the
  panel refresh rates from the need of the app in focus, with a Settings
  homepage entry (automatic or a fixed rate) that overrides the service,
  `modules/pixel-shift/` shifts the content of OLED panels against burn-in,
  `modules/dock/` is the tile choosing desktop windowing or the plain console
  over a docked device, and [`modules/branding/`](modules/branding/README.md) is
  the branding template: the caller gives a boot animation, recovery pictures
  and recovery colours, and nothing of them is baked in.
- `manifests/device.xml`: the Thor device manifest.
- `tools/`: the module and manifest generators, the patch applier, the
  integration tool and the checks.
- `.github/actions/linux-android/`: the composite action for an existing
  workflow.
- `.github/workflows/integrate.yml`: the reusable workflow; `build.yml` builds
  the ROM of this repository on a one-shot dispatch.
- `tests/`: offline unit tests run by `python3 -m unittest discover -s tests -p 'test_*.py'`, plus the device acceptance scripts `tests/<ticket>/test.sh` (run against the console: `tests/l43/test.sh` checks Widevine L3 and SELinux Enforcing).

## License

Apache-2.0 for the files of this repository (SPDX headers); the upstream
projects keep their own licenses.
