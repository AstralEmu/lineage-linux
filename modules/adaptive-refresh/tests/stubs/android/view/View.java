// SPDX-License-Identifier: Apache-2.0
package android.view;

import android.content.Context;

/** Test stub of the platform View surface the entry uses. */
public class View {
    public static class LayoutParams {
        public static final int MATCH_PARENT = -1;
        public static final int WRAP_CONTENT = -2;

        public LayoutParams(int width, int height) {
        }
    }

    public View(Context context) {
    }

    public void setId(int id) {
    }

    public void setTag(Object tag) {
    }

    public Object getTag() {
        return null;
    }
}
