// SPDX-License-Identifier: Apache-2.0
package org.lineageos.server.pixelshift;

/**
 * Serpentine walk of the square [-radius, radius]^2, one pixel per step, the
 * scheme of BurnInProtectionHelper#adjustOffsets. Starts at the centre. Plain
 * Java, so that the host tests run it.
 */
final class PixelShiftPath {
    private final int mRadius;
    private int mX;
    private int mY;
    private int mXDirection = 1;
    private int mYDirection = 1;

    PixelShiftPath(int radius) {
        if (radius < 1) {
            throw new IllegalArgumentException("radius must be positive: " + radius);
        }
        mRadius = radius;
    }

    void advance() {
        if (Math.abs(mX + mXDirection) <= mRadius) {
            mX += mXDirection;
            return;
        }
        mXDirection = -mXDirection;
        if (Math.abs(mY + mYDirection) <= mRadius) {
            mY += mYDirection;
        } else {
            mYDirection = -mYDirection;
        }
    }

    int x() {
        return mX;
    }

    int y() {
        return mY;
    }
}
