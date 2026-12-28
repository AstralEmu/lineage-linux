// SPDX-License-Identifier: Apache-2.0
package org.lineageos.refresh.entry;

import android.view.Display;

/** The mode choices of the Settings entry, on the host JVM. */
public final class PolicyTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    private static Display.Mode mode(float hz) {
        return new Display.Mode(1, 1920, 1080, hz);
    }

    private static Display.Mode[] panel() {
        return new Display.Mode[] {mode(120.00001f), mode(60.000004f), mode(120.00001f)};
    }

    private static int[] rates() {
        return ModePolicy.rates(panel());
    }

    private static void testTheRatesAreRoundedSortedUnique() {
        int[] rates = rates();
        check(rates.length == 2, "rates: " + rates.length + " entries");
        check(rates[0] == 60, "lowest rate: " + rates[0]);
        check(rates[1] == 120, "highest rate: " + rates[1]);
    }

    private static void testTheValueListIsAutoThenOnePerRate() {
        String[] values = ModePolicy.values(rates());
        check(values.length == 3, "values: " + values.length + " entries");
        check(ModePolicy.AUTO.equals(values[0]), "the first value is auto: " + values[0]);
        check("60".equals(values[1]), "the second value: " + values[1]);
        check("120".equals(values[2]), "the third value: " + values[2]);
    }

    private static void testTheSelectionIsAccepted() {
        check(ModePolicy.selection("auto", rates()) == 0, "auto selection");
        check(ModePolicy.selection("60", rates()) == 1, "60 selection");
        check(ModePolicy.selection("120", rates()) == 2, "120 selection");
        check(ModePolicy.selection("banana", rates()) == 0, "a broken value reads as auto");
        check(ModePolicy.selection("90", rates()) == 0, "an unsupported value reads as auto");
        check(ModePolicy.selection(null, rates()) == 0, "an unset key reads as auto");
    }

    private static void testOnlyListedRatesAreSelectable() {
        check(ModePolicy.selectable(ModePolicy.AUTO, rates()), "auto is selectable");
        check(ModePolicy.selectable("120", rates()), "a listed rate is selectable");
        check(!ModePolicy.selectable("90", rates()), "an unsupported rate");
        check(!ModePolicy.selectable("banana", rates()), "a non numeric value");
    }

    private static void testOpeningThePickerDoesNotCloseIt() {
        AdaptiveRefreshEntryActivity picker = new AdaptiveRefreshEntryActivity();
        picker.onCreate(null);
        check(picker.finishCount == 0,
            "showing the current choice closed the picker " + picker.finishCount + " time(s)");
    }

    public static void main(String[] args) {
        testOpeningThePickerDoesNotCloseIt();
        testTheRatesAreRoundedSortedUnique();
        testTheValueListIsAutoThenOnePerRate();
        testTheSelectionIsAccepted();
        testOnlyListedRatesAreSelectable();
        System.out.println("policy tests passed");
    }

    private PolicyTest() {}
}
