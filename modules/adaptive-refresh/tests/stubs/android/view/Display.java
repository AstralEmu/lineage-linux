// SPDX-License-Identifier: Apache-2.0
package android.view;

/** Test stub of the platform Display and its modes. */
public class Display {
    public static final int DEFAULT_DISPLAY = 0;
    public static final int TYPE_INTERNAL = 1;
    public static final int TYPE_VIRTUAL = 2;
    public static final int TYPE_OVERLAY = 3;

    public int getType() {
        return TYPE_INTERNAL;
    }

    public int getDisplayId() {
        return DEFAULT_DISPLAY;
    }

    public Mode[] getSupportedModes() {
        return new Mode[0];
    }

    public static final class Mode {
        private final int mModeId;
        private final int mWidth;
        private final int mHeight;
        private final float mRefreshRate;

        public Mode(int modeId, int width, int height, float refreshRate) {
            mModeId = modeId;
            mWidth = width;
            mHeight = height;
            mRefreshRate = refreshRate;
        }

        public int getModeId() {
            return mModeId;
        }

        public int getPhysicalWidth() {
            return mWidth;
        }

        public int getPhysicalHeight() {
            return mHeight;
        }

        public float getRefreshRate() {
            return mRefreshRate;
        }
    }
}
