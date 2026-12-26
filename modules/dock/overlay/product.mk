# SPDX-License-Identifier: Apache-2.0
# Dock profiles. vendor/extra/product.mk inherits this fragment with
#   $(call inherit-product-if-exists, vendor/extra/dock/product.mk)
# (the inherit line is written by tools/integrate.py).
PRODUCT_PACKAGES += \
    DockTile \
    DockDesktopOverlay
