# SPDX-License-Identifier: Apache-2.0
# Adaptive refresh. vendor/extra/product.mk inherits this fragment with
#   $(call inherit-product-if-exists, vendor/extra/adaptive-refresh/product.mk)
# (the inherit line is written by tools/integrate.py).
PRODUCT_PACKAGES += \
    adaptive-refresh-service \
    adaptive-refresh-settings

PRODUCT_COPY_FILES += \
    vendor/extra/adaptive-refresh/options.conf:\$(TARGET_COPY_OUT_SYSTEM_EXT)/etc/adaptive-refresh/options.conf
