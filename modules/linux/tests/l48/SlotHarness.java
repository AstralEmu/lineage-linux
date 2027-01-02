// SPDX-License-Identifier: Apache-2.0
// L59: behaviour of the icon slot rule, compiled from the patched frameworks/base
// source (LinuxAppIconSlot.java) with the host JDK. A launcher reads the icon of an
// entry from the resource id of its activity info, so each entry names a slot
// resource of the publisher; the publisher fills that resource with the app's icon.
package com.android.server.pm;

public final class SlotHarness {
    private static int failed;

    private static void check(boolean ok, String what) {
        if (!ok) {
            failed++;
            System.err.println("FAIL: " + what);
        }
    }

    public static void main(String[] args) {
        // nominal: a slot names one resource, another slot another one
        check("linux_app_icon_0".equals(LinuxAppIconSlot.resourceName(0)), "slot 0 name");
        check("linux_app_icon_599".equals(LinuxAppIconSlot.resourceName(599)), "slot 599 name");
        check(!LinuxAppIconSlot.resourceName(1).equals(LinuxAppIconSlot.resourceName(11)),
                "two slots never share a resource");
        check(7 == LinuxAppIconSlot.slotOf(7), "a published slot is kept");

        // edge: the first and a large slot are plain numbers, no padding
        check("linux_app_icon_10".equals(LinuxAppIconSlot.resourceName(10)), "no padding");
        check(LinuxAppIconSlot.slotOf(0) == 0, "slot 0 is a slot");

        // error: no slot published, or a negative one, names no resource
        check(LinuxAppIconSlot.NONE < 0, "NONE is not a slot");
        check(LinuxAppIconSlot.slotOf(-5) == LinuxAppIconSlot.NONE, "a negative value is no slot");
        check(LinuxAppIconSlot.slotOf(LinuxAppIconSlot.NONE) == LinuxAppIconSlot.NONE, "NONE stays none");
        check(LinuxAppIconSlot.resourceName(LinuxAppIconSlot.NONE) == null, "no slot, no resource");
        check(LinuxAppIconSlot.resourceName(-1) == null, "negative slot, no resource");

        // the key the publisher writes is the key read here
        check("icon_slot".equals(LinuxAppIconSlot.EXTRA), "extras key");
        check("drawable".equals(LinuxAppIconSlot.RESOURCE_TYPE), "resource type");

        if (failed != 0) {
            System.exit(1);
        }
        System.out.println("slot harness: ok");
    }
}
