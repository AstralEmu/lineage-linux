// SPDX-License-Identifier: Apache-2.0
// L59: behaviour of the entry identity rule, compiled from the patched
// frameworks/base source (LinuxAppEntryIdentity.java) with the host JDK. The
// launcher copy of a shortcut carries no bitmap path (ShortcutInfo
// CLONE_REMOVE_FOR_LAUNCHER), so the stamp is read from the icon pixels the
// service decoded, never from the shortcut.
package com.android.server.pm;

public final class IdentityHarness {
    private static final String HOLDER = "org.lineageos.pcwayland.LaunchActivity";
    private static final char MARK = '!';
    private static int failed;

    private static void check(boolean ok, String what) {
        if (!ok) {
            failed++;
            System.err.println("FAIL: " + what);
        }
    }

    public static void main(String[] args) {
        final byte[] glyph = {1, 2, 3, 4, 5, 6, 7, 8};
        final byte[] other = {1, 2, 3, 4, 5, 6, 7, 9};

        // nominal: the same pixels always give the same class (a mere re-publish
        // keeps the component, so the home-screen placement stays)
        final String stamp = LinuxAppEntryIdentity.iconStamp(glyph, 2, 1);
        check(stamp != null && !stamp.isEmpty(), "a decoded icon has a stamp");
        check(stamp.equals(LinuxAppEntryIdentity.iconStamp(glyph.clone(), 2, 1)),
                "the same pixels give the same stamp");
        final String name = LinuxAppEntryIdentity.className(HOLDER, MARK, "pm/org.kde.discover", stamp);
        check(name.equals(LinuxAppEntryIdentity.className(HOLDER, MARK, "pm/org.kde.discover",
                LinuxAppEntryIdentity.iconStamp(glyph.clone(), 2, 1))), "a re-publish keeps the class");

        // another icon renames the entry, so a launcher cache re-decodes it
        check(!stamp.equals(LinuxAppEntryIdentity.iconStamp(other, 2, 1)), "other pixels, other stamp");
        check(!stamp.equals(LinuxAppEntryIdentity.iconStamp(glyph, 1, 2)), "other geometry, other stamp");

        // the launcher copy case: the id is recovered whatever the stamp
        check("pm/org.kde.discover".equals(LinuxAppEntryIdentity.shortcutId(name, HOLDER, MARK)),
                "the shortcut id survives the stamp");
        check("pm/org.kde.discover".equals(LinuxAppEntryIdentity.shortcutId(
                LinuxAppEntryIdentity.className(HOLDER, MARK, "pm/org.kde.discover", null), HOLDER, MARK)),
                "an unstamped class still parses");

        // edge: an id holding a marker is not cut by the stamp
        final String odd = LinuxAppEntryIdentity.className(HOLDER, MARK, "a", stamp);
        check("a".equals(LinuxAppEntryIdentity.shortcutId(odd, HOLDER, MARK)), "short id");

        // error: no pixels means no stamp, so no entry is listed with a fallback
        check(LinuxAppEntryIdentity.iconStamp(null, 0, 0) == null, "no pixels, no stamp");
        check(LinuxAppEntryIdentity.iconStamp(new byte[0], 0, 0) == null, "empty pixels, no stamp");
        check(LinuxAppEntryIdentity.shortcutId("other.Class", HOLDER, MARK) == null, "not an entry");
        check(LinuxAppEntryIdentity.shortcutId(null, HOLDER, MARK) == null, "null name");
        check(LinuxAppEntryIdentity.shortcutId(HOLDER, HOLDER, MARK) == null, "the bare holder");

        if (failed != 0) {
            System.exit(1);
        }
        System.out.println("identity harness: ok");
    }
}
