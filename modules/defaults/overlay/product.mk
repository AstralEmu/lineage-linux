# SPDX-License-Identifier: MPL-2.0
# First-boot defaults. vendor/extra/product.mk inherits this fragment with
#   $(call inherit-product-if-exists, vendor/extra/defaults/product.mk)
# (the inherit line is written by tools/integrate.py).
PRODUCT_PACKAGES += \
    defaults-settings

PRODUCT_COPY_FILES += \
    vendor/extra/defaults/options.conf:$(TARGET_COPY_OUT_SYSTEM_EXT)/etc/defaults/options.conf \
    vendor/extra/defaults/options.conf:$(TARGET_COPY_OUT_VENDOR)/etc/defaults/options.conf \
    vendor/extra/defaults/init/defaults-swappiness.sh:$(TARGET_COPY_OUT_VENDOR)/bin/defaults-swappiness.sh \
    vendor/extra/defaults/init/defaults-swappiness.rc:$(TARGET_COPY_OUT_VENDOR)/etc/init/defaults-swappiness.rc
