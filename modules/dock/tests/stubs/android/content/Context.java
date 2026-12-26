// SPDX-License-Identifier: Apache-2.0
// Host stub of the platform class: only what the dock module sources read.
package android.content;

public abstract class Context {
    /** The resolver of the global settings (resolved by the platform). */
    public ContentResolver getContentResolver() {
        throw new UnsupportedOperationException("stub");
    }

    /** Returns a string resource of the app (resolved by the platform). */
    public String getString(int resId) {
        throw new UnsupportedOperationException("stub");
    }
}
