// SPDX-License-Identifier: Apache-2.0
package org.lineageos.dock;

import java.util.ArrayList;
import java.util.List;

/** Host test of the profile logic against a recording store. */
public final class DockProfilesTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    /** A store recording every put. */
    private static final class FakeStore implements DockProfiles.Store {
        String value;
        final List<String> puts = new ArrayList<>();

        @Override
        public String get() {
            return value;
        }

        @Override
        public void put(String value) {
            puts.add(value);
            this.value = value;
        }
    }

    public static void main(String[] args) {
        check(DockProfiles.SETTING.equals("override_desktop_mode_features"),
                "the Settings.Global key of the desktop mode developer option");
        check(DockProfiles.DESKTOP.equals("1") && DockProfiles.CONSOLE.equals("0"),
                "the ToggleOverride values of DesktopModeFlags (1 ON, 0 OFF)");

        check(DockProfiles.profileOf(null).equals("console"), "unset is console");
        check(DockProfiles.profileOf("").equals("console"), "empty is console");
        check(DockProfiles.profileOf("0").equals("console"), "OFF is console");
        check(DockProfiles.profileOf("-1").equals("console"), "UNSET flag value is console");
        check(DockProfiles.profileOf("garbage").equals("console"), "unknown is console");
        check(DockProfiles.profileOf("1").equals("desktop"), "ON is desktop");

        final FakeStore store = new FakeStore();
        check(DockProfiles.profile(store).equals("console"), "unset store reads console");
        DockProfiles.toDesktop(store);
        check(store.puts.equals(List.of("1")), "desktop writes 1: " + store.puts);
        check(DockProfiles.profile(store).equals("desktop"), "store now reads desktop");
        DockProfiles.toggle(store);
        check(store.puts.equals(List.of("1", "0")), "toggle from desktop writes 0: " + store.puts);
        check(DockProfiles.profile(store).equals("console"), "store reads console");
        DockProfiles.toggle(store);
        check(store.puts.equals(List.of("1", "0", "1")), "toggle from console writes 1: " + store.puts);
        check(DockProfiles.profile(store).equals("desktop"), "store reads desktop");

        // A value the user or the dev option wrote is preserved until a toggle.
        final FakeStore already = new FakeStore();
        already.value = "0";
        DockProfiles.toDesktop(already);
        check(already.value.equals("1"), "explicit OFF is replaced");

        System.out.println("DockProfilesTest ok");
    }
}
