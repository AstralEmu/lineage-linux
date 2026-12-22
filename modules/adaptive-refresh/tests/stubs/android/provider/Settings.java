// SPDX-License-Identifier: Apache-2.0
package android.provider;

import android.content.ContentResolver;

/** Test stub of the platform Settings provider surface the entry uses. */
public final class Settings {
    public static final class System {
        public static String getString(ContentResolver resolver, String name) {
            return null;
        }

        public static boolean putString(ContentResolver resolver, String name, String value) {
            return true;
        }
    }

    private Settings() {}
}
