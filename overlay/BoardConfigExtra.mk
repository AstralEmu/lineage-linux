# SPDX-License-Identifier: Apache-2.0
# Board settings contributed by this repository. In a synced tree the file
# belongs at vendor/extra/BoardConfigExtra.mk, which
# build/make/core/board_config.mk:255 includes after the device BoardConfig.

# Container kernel options (ticket L5), the fragment overlay/kernel/container.config.
# TARGET_KERNEL_CONFIG names configs relative to <TARGET_KERNEL_SOURCE>/arch/<arch>/configs,
# so tools/kernel_config.py install copies the fragment there before the kernel
# configuration is generated; this append then merges it last, after gki_defconfig
# and the vendor fragments, so its values override theirs.
TARGET_KERNEL_CONFIG += container.config
