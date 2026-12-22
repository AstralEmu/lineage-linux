# Filesystems extension module

The filesystems of removable volumes for a LineageOS 24 tree: the btrfs and
NTFS3 kernel fragment, the vold support that mounts such volumes, and the
sepolicy type the NTFS3 superblock is labelled with. The content is the
proven storage feature of the Thor ROM (the kernel config and the vold
patch it runs), reshaped as a module.

## What it adds to a tree

- `patches/vold/0001-mount-btrfs-and-ntfs3-volumes.patch`: applied to the pinned `system/vold`: a `Btrfs` class, the public-volume dispatch branches, the ntfs3 mounts (a volume blkid reports as "ntfs" mounts through the in-kernel driver with `iocharset=utf8,uid=,gid=,umask=`) and the ownership normalisation the btrfs mount runs after it mounts.

- `overlay/kernel/filesystems.config`: the kernel fragment, copied into `<TARGET_KERNEL_SOURCE>/arch/<arch>/configs` and appended to `TARGET_KERNEL_CONFIG`.

- `overlay/sepolicy/`: installed as `vendor/extra/filesystems/sepolicy/` and exported with `SYSTEM_EXT_PRIVATE_SEPOLICY_DIRS`: the private type `filesystems_ntfs3` (`sdcard_type, fs_type, mlstrustedobject`) and the `genfscon ntfs3 /` label.

- The local manifest `.repo/local_manifests/filesystems.xml`, which pins `system/vold` at the commit the patch was written against.

## One step in a caller workflow

```yaml
      - name: Add the filesystems extension module
        uses: AstralEmu/lineage-linux/.github/actions/linux-android@flow
        with:
          modules: filesystems
          tree: ${{ github.workspace }}/lineage
```

Or from the command line, after your `repo sync`:

```sh
python3 tools/use_linux_android.py --tree /path/to/lineage --stack . --modules filesystems
```

## The kernel sources are required

The fragment is installed into the kernel tree: a tree without `TARGET_KERNEL_SOURCE` (the device kernel sources, synced by `repo`) fails `apply` with "no kernel configs directory". `TARGET_KERNEL_CONFIG` and `TARGET_KERNEL_SOURCE` of the device board files tell the integration where; nothing else of the tree is read.
