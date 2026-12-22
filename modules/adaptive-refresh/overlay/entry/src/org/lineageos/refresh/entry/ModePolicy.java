// SPDX-License-Identifier: Apache-2.0
package org.lineageos.refresh.entry;

import android.view.Display;

import java.util.TreeSet;

/**
 * The choice list of the Settings entry, built from the modes the panel
 * reports at runtime. Plain Java, so that the host tests run it.
 */
final class ModePolicy {
    /** The system settings key the service honours. */
    static final String MODE_KEY = "adaptive_refresh_mode";
    /** The key value that hands every decision back to the service. */
    static final String AUTO = "auto";

    private ModePolicy() {}

    /** The distinct full-Hz rates of the runtime mode list, ascending. */
    static int[] rates(Display.Mode[] modes) {
        TreeSet<Integer> rates = new TreeSet<>();
        for (Display.Mode mode : modes) {
            rates.add(Math.round(mode.getRefreshRate()));
        }
        int[] out = new int[rates.size()];
        int index = 0;
        for (int rate : rates) {
            out[index++] = rate;
        }
        return out;
    }

    /** The selectable values: auto first, then one string per rate. */
    static String[] values(int[] rates) {
        String[] values = new String[rates.length + 1];
        values[0] = AUTO;
        for (int i = 0; i < rates.length; i++) {
            values[i + 1] = String.valueOf(rates[i]);
        }
        return values;
    }

    /** True when the entry may write the value: auto, or a listed rate. */
    static boolean selectable(String value, int[] rates) {
        if (AUTO.equals(value)) {
            return true;
        }
        int rate = rate(value);
        if (rate < 0) {
            return false;
        }
        for (int listed : rates) {
            if (listed == rate) {
                return true;
            }
        }
        return false;
    }

    /**
     * The index in values() of the value the key carries, 0 (auto) when the
     * key is unset or names neither auto nor a listed rate.
     */
    static int selection(String current, int[] rates) {
        String[] values = values(rates);
        if (current != null) {
            for (int i = 0; i < values.length; i++) {
                if (values[i].equals(current)) {
                    return i;
                }
            }
        }
        return 0;
    }

    private static int rate(String value) {
        try {
            return Integer.parseInt(value);
        } catch (NumberFormatException broken) {
            return -1;
        }
    }
}
