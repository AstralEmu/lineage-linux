// SPDX-License-Identifier: Apache-2.0
// Host stub of the platform class: only what the dock module sources read.
package android.service.quicksettings;

public class Tile {
    public static final int STATE_ACTIVE = 1;
    public static final int STATE_INACTIVE = 0;

    public void setState(int state) {
        throw new UnsupportedOperationException("stub");
    }

    public void setSubtitle(CharSequence subtitle) {
        throw new UnsupportedOperationException("stub");
    }

    public void updateTile() {
        throw new UnsupportedOperationException("stub");
    }
}
