// SPDX-License-Identifier: Apache-2.0
package org.lineageos.dock;

/**
 * The two dock profiles and the global setting that chooses them.
 *
 * <p>The device carries the two desktop mode support bools as true (static
 * {@code DockDesktopOverlay}), so the whole choice is the value of the desktop
 * mode developer option, Settings.Global
 * DEVELOPMENT_OVERRIDE_DESKTOP_MODE_FEATURES ("override_desktop_mode_features",
 * frameworks/base/core/java/android/provider/Settings.java): 1 is OVERRIDE_ON
 * and 0 is OVERRIDE_OFF in DesktopModeFlags.ToggleOverride
 * (frameworks/base/core/java/android/window/DesktopModeFlags.java), forced over
 * the release value of the enable_desktop_windowing_mode flag either way.
 * Plain Java, so the host tests run it.
 */
public final class DockProfiles {
    /** The Settings.Global key of the desktop mode developer option. */
    public static final String SETTING = "override_desktop_mode_features";
    /** The setting value that forces desktop windowing on. */
    public static final String DESKTOP = "1";
    /** The setting value that forces desktop windowing off. */
    public static final String CONSOLE = "0";
    /** Profile name shown by the tile when desktop windowing is forced on. */
    public static final String DESKTOP_PROFILE = "desktop";
    /** Profile name otherwise, including an unset or unreadable setting. */
    public static final String CONSOLE_PROFILE = "console";

    /** Reads and writes the profile setting; the service binds the framework. */
    public interface Store {
        String get();

        void put(String value);
    }

    /** The profile named by a setting value; anything unknown is the console. */
    public static String profileOf(String value) {
        return DESKTOP.equals(value) ? DESKTOP_PROFILE : CONSOLE_PROFILE;
    }

    /** The current profile of a setting store. */
    public static String profile(Store store) {
        return profileOf(store.get());
    }

    /** Writes the desktop profile. */
    public static void toDesktop(Store store) {
        store.put(DESKTOP);
    }

    /** Writes the console profile. */
    public static void toConsole(Store store) {
        store.put(CONSOLE);
    }

    /** Writes the profile other than the current one. */
    public static void toggle(Store store) {
        if (DESKTOP_PROFILE.equals(profileOf(store.get()))) {
            toConsole(store);
        } else {
            toDesktop(store);
        }
    }

    private DockProfiles() {
    }
}
