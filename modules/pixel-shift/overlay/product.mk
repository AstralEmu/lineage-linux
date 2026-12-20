# SPDX-License-Identifier: Apache-2.0
# Pixel shift of every panel from system_server. vendor/extra/product.mk inherits
# this fragment (the inherit line is written by tools/integrate.py).
PRODUCT_PACKAGES += \
    pixelshift-service \
    PixelShiftOverlay

# _EXTRA appends after the platform jars whatever the makefile inheritance order
# (build/make/core/product.mk), as device/google/atv/products/atv_system_ext.mk does.
PRODUCT_SYSTEM_SERVER_JARS_EXTRA += system_ext:pixelshift-service
