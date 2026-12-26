// SPDX-License-Identifier: Apache-2.0
package org.lineageos.dock;

import android.provider.Settings;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/**
 * The Quick Settings tile choosing the dock profile. The state follows the
 * setting; a click writes the other profile. QS calls onStartListening and
 * onClick; the tile is updated with updateTile right after every change.
 */
public class DockTileService extends TileService {
    /** The profile setting, created at the first use (a test binds its own). */
    private DockProfiles.Store mStore;

    /** The profile setting of this instance, created at the first use. */
    DockProfiles.Store store() {
        if (mStore == null) {
            mStore = createStore();
        }
        return mStore;
    }

    /** The setting through the framework Settings.Global API. */
    DockProfiles.Store createStore() {
        return new DockProfiles.Store() {
            @Override
            public String get() {
                return Settings.Global.getString(
                        getContentResolver(), DockProfiles.SETTING);
            }

            @Override
            public void put(String value) {
                Settings.Global.putString(
                        getContentResolver(), DockProfiles.SETTING, value);
            }
        };
    }

    @Override
    public void onStartListening() {
        refresh();
    }

    @Override
    public void onClick() {
        DockProfiles.toggle(store());
        refresh();
    }

    /** The tile mirrors the profile; without a tile QS is not bound yet. */
    void refresh() {
        final Tile tile = getQsTile();
        if (tile == null) {
            return;
        }
        final boolean desktop = DockProfiles.DESKTOP_PROFILE.equals(
                DockProfiles.profileOf(store().get()));
        tile.setState(desktop ? Tile.STATE_ACTIVE : Tile.STATE_INACTIVE);
        tile.setSubtitle(getString(desktop
                ? R.string.profile_desktop
                : R.string.profile_console));
        tile.updateTile();
    }
}
