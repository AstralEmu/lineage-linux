// SPDX-License-Identifier: Apache-2.0
package android.widget;

import android.content.Context;

/** Test stub of the platform RadioGroup. */
public class RadioGroup extends LinearLayout {
    public RadioGroup(Context context) {
        super(context);
    }

    public void setOnCheckedChangeListener(OnCheckedChangeListener listener) {
    }

    public void check(int id) {
    }

    public interface OnCheckedChangeListener {
        void onCheckedChanged(RadioGroup group, int checkedId);
    }
}
