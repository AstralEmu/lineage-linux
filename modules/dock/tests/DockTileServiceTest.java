// SPDX-License-Identifier: Apache-2.0
package org.lineageos.dock;

import android.service.quicksettings.Tile;

import java.util.HashMap;
import java.util.Map;

/** Host test of the tile service: the real onStartListening and onClick
 * paths, with the Settings.Global seam bound to a map. */
public final class DockTileServiceTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    /** A tile recording every call. */
    private static final class FakeTile extends Tile {
        int state = -1;
        CharSequence subtitle;
        int updates;

        @Override
        public void setState(int state) {
            this.state = state;
        }

        @Override
        public void setSubtitle(CharSequence subtitle) {
            this.subtitle = subtitle;
        }

        @Override
        public void updateTile() {
            updates++;
        }
    }

    /** The service with its store bound to a map. */
    private static class TestService extends DockTileService {
        final Map<String, String> setting = new HashMap<>();
        final FakeTile tile = new FakeTile();

        {
            setting.put(DockProfiles.SETTING, DockProfiles.CONSOLE);
        }

        @Override
        DockProfiles.Store createStore() {
            return new DockProfiles.Store() {
                @Override
                public String get() {
                    return setting.get(DockProfiles.SETTING);
                }

                @Override
                public void put(String value) {
                    setting.put(DockProfiles.SETTING, value);
                }
            };
        }

        @Override
        public Tile getQsTile() {
            return tile;
        }

        @Override
        public String getString(int resId) {
            return resId == R.string.profile_desktop ? "Desktop" : "Console";
        }
    }

    public static void main(String[] args) {
        final TestService service = new TestService();
        final FakeTile tile = service.tile;

        // QS bound, console at boot: inactive and labelled Console.
        service.onStartListening();
        check(service.tile.state == Tile.STATE_INACTIVE, "console renders inactive");
        check("Console".equals(service.tile.subtitle.toString()), "console subtitle: "
                + service.tile.subtitle);

        // A click switches to desktop and re-renders.
        service.onClick();
        check(service.setting.get(DockProfiles.SETTING).equals("1"),
                "click writes the ON value");
        check(tile.state == Tile.STATE_ACTIVE, "toggling in renders active");
        check("Desktop".equals(tile.subtitle.toString()), "desktop subtitle: " + tile.subtitle);
        check(tile.updates == 2, "tile updated twice: " + tile.updates);

        // Another click switches back to console.
        service.onClick();
        check(service.setting.get(DockProfiles.SETTING).equals("0"),
                "second click writes the OFF value");
        check(tile.state == Tile.STATE_INACTIVE, "toggling out renders inactive");
        check(tile.updates == 3, "tile updated three times: " + tile.updates);

        // A tile rendered from an unset setting shows the console state.
        service.setting.clear();
        service.onStartListening();
        check(service.tile.state == Tile.STATE_INACTIVE, "unset rendering is console");

        // Without a bound tile nothing renders, but a click still switches.
        final TestService unbound = new TestService() {
            @Override
            public Tile getQsTile() {
                return null;
            }
        };
        unbound.onStartListening();
        unbound.onClick();
        check(unbound.store().get().equals("1"), "a click without a tile still switches");
        check(unbound.store().get().equals(
                DockProfiles.DESKTOP), "the switch went through the real store");

        System.out.println("DockTileServiceTest ok");
    }
}
