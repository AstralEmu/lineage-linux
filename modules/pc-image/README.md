# pc-image: the container shipped in the ROM (L37)

The ROM carries the postmarketOS/Alpine + systemd container the owner decided on, built
by `image/build-image.sh` (L36) and published once per build as the `pc-image.zip` asset
of the `pc-image` release of this repository (`.github/workflows/image.yml`, resolved at
build time like every rolling artifact of the project).

The release exists once `.github/workflows/image.yml` has run at least once on `flow`, and
it refreshes on a person's push touching `image/**` or the workflow file: the pushes of the
tk automation carry the repository token and a token push starts no workflow. Until the
first run, the supply refuses loud instead of placing an unchecked archive.

- Nothing is preinstalled that the owner kept out: the image holds Discover (the Linux app
  store, apk backend), the apk repositories of the channels and of the signed apk repository
  (`apk-repo/`), and the `steam` package comes from that repository and is installed at the
  user's choice in Discover. Nothing of Steam is inside the image.
- The privileged profile is a build option of the profile work (L39): this module embeds the
  image the confined default runs.

## What the module writes into a tree

- `vendor/extra/pc-image/image/`: the resolved image, in the image server layout
  `PcTerminal`'s `ImageIndex.kt` reads, as one zstd archive recompressed from the published
  one, with its `SHA256SUMS` rewritten for the archive the ROM embeds.
- `vendor/extra/pc-image/image/image.mk`: the product copy lines of that exact resolved
  serial (generated, never by hand).
- The image lands at `/system_ext/pc-image`, where the daemon's provisioning (`pc-containerd`
  0012) picks it at first boot: one container per user named after the image's distro,
  extracted after the archive's sums verify, nothing left behind on any refusal. Every attempt
  appends one outcome line to `/data/linux/provision.log`: the init service loses the daemon's
  stderr, so the reason a first boot provisions nothing stays readable on the device.

One step in a caller's workflow:

```yaml
      - name: Add the pc-image
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: pc-image
          tree: ${{ github.workspace }}/lineage
```

## Options

None. The supply resolves the youngest published image; `PC_IMAGE_LOCAL_DIR` points a
builder with a locally built `out/pc-image` at that directory instead of the releases.

## Tests

`tests/test_pc_image.py` (the supply: resolutions, refusals, idempotence, the generated
copy lines) and`modules/pc-image/tests/test.sh`, which fetches the pinned PcTerminal,
applies the pc-containerd patches in order and runs the daemon's own suite, the
provisioning tests and the podman subid provisioning of 0022 included.
