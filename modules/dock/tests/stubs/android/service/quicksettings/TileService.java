// SPDX-License-Identifier: Apache-2.0
// Host stub of the platform class: only what the dock module sources read.
package android.service.quicksettings;

import android.app.Service;

public class TileService extends Service {
    /** The tile QS has bound, or null before the first binding. */
    public Tile getQsTile() {
        return null;
    }

    /** Called by QS when the tile becomes visible. */
    public void onStartListening() {
    }

    /** Called by QS on a click. */
    public void onClick() {
    }
}
