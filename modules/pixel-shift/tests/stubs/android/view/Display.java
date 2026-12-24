// SPDX-License-Identifier: Apache-2.0
package android.view;

public class Display {
    public static final int TYPE_INTERNAL = 1;
    public static final int TYPE_EXTERNAL = 2;
    public static final int TYPE_OVERLAY = 4;
    public static final int TYPE_VIRTUAL = 5;

    private final int mId;
    private final int mType;

    public Display(int id, int type) {
        mId = id;
        mType = type;
    }

    public int getDisplayId() {
        return mId;
    }

    public int getType() {
        return mType;
    }
}
