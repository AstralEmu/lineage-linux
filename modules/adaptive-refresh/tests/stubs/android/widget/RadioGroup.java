// SPDX-License-Identifier: Apache-2.0
package android.widget;

import android.content.Context;

/** Test stub of the platform RadioGroup. */
public class RadioGroup extends LinearLayout {
    public RadioGroup(Context context) {
        super(context);
    }

    private OnCheckedChangeListener mListener;
    private int mChecked = -1;

    public void setOnCheckedChangeListener(OnCheckedChangeListener listener) {
        mListener = listener;
    }

    /** As on the platform, a check from the code calls the listener already set. */
    public void check(int id) {
        if (id == mChecked) {
            return;
        }
        mChecked = id;
        if (mListener != null) {
            mListener.onCheckedChanged(this, id);
        }
    }

    public interface OnCheckedChangeListener {
        void onCheckedChanged(RadioGroup group, int checkedId);
    }
}
