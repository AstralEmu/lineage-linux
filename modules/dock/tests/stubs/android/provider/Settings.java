// SPDX-License-Identifier: Apache-2.0
// Host stub of the platform class: only what the dock module sources read.
package android.provider;

import android.content.ContentResolver;

public final class Settings {
    /** The global settings table of the platform. */
    public static final class Global {
        public static String getString(ContentResolver cr, String key) {
            throw new UnsupportedOperationException("stub");
        }

        public static boolean putString(ContentResolver cr, String key, String value) {
            throw new UnsupportedOperationException("stub");
        }

        private Global() {
        }
    }

    private Settings() {
    }
}
