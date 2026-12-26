# SPDX-License-Identifier: Apache-2.0
# The pc-hid helper of the containers for USB HID. vendor/extra/product.mk
# inherits this fragment with
#   $(call inherit-product-if-exists, vendor/extra/pc-hid/product.mk)
# (the inherit line is written by tools/integrate.py).
PRODUCT_PACKAGES += \
    pc-hid
