// SPDX-License-Identifier: Apache-2.0
package android.content;

import android.content.res.Resources;

/** Test stub of the platform Context surface the entry uses. */
public class Context {
    public ContentResolver getContentResolver() {
        return null;
    }

    public Object getSystemService(Class<?> serviceClass) {
        return null;
    }

    public String getString(int resId) {
        return "";
    }

    public Resources getResources() {
        return null;
    }
}
