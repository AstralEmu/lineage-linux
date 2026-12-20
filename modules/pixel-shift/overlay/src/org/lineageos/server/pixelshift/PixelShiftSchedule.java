// SPDX-License-Identifier: Apache-2.0
package org.lineageos.server.pixelshift;

/**
 * Offsets over time: the one-pixel walk every step, and every four hours a
 * deep "panel refresh": 8 pixels to each
 * side for 30 seconds. Plain Java, so that the host tests run it.
 */
final class PixelShiftSchedule {
    static final long STEP_INTERVAL_MS = 60_000L;
    static final long REFRESH_HOLD_MS = 30_000L;
    static final int STEPS_PER_REFRESH = (int) (4 * 60 * 60_000L / STEP_INTERVAL_MS);
    private static final int[][] REFRESH = {{8, 0}, {0, 8}, {-8, 0}, {0, -8}};

    private final PixelShiftPath mPath;
    private int mSteps;
    /** Next refresh position, REFRESH.length when no refresh runs. */
    private int mRefresh = REFRESH.length;
    private boolean mRefreshing;
    private int mX;
    private int mY;

    PixelShiftSchedule(int radius) {
        mPath = new PixelShiftPath(radius);
    }

    /** Moves to the next offset and returns how long it is held. */
    long advance() {
        if (!mRefreshing && ++mSteps % STEPS_PER_REFRESH == 0) {
            mRefreshing = true;
            mRefresh = 0;
        }
        if (mRefresh < REFRESH.length) {
            mX = REFRESH[mRefresh][0];
            mY = REFRESH[mRefresh][1];
            mRefresh++;
            return REFRESH_HOLD_MS;
        }
        mRefreshing = false;
        mPath.advance();
        mX = mPath.x();
        mY = mPath.y();
        return STEP_INTERVAL_MS;
    }

    int x() {
        return mX;
    }

    int y() {
        return mY;
    }
}
