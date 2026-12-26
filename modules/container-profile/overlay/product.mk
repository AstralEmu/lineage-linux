# SPDX-License-Identifier: Apache-2.0
# The container profile the caller chose. vendor/extra/product.mk inherits this
# fragment with
#   $(call inherit-product-if-exists, vendor/extra/container-profile/product.mk)
# (the inherit line is written by tools/integrate.py).
#
# The one wiring of the module: the rendered options.conf is copied into the
# image, where pc-containerd reads it at
# /system_ext/etc/container-profile/options.conf (modules/container-profile/
# README.md, "How pc-containerd applies it"). confined (the default) and
# privileged both travel the same way; the daemon decides from the value.
PRODUCT_COPY_FILES += \
    vendor/extra/container-profile/options.conf:$(TARGET_COPY_OUT_SYSTEM_EXT)/etc/container-profile/options.conf
