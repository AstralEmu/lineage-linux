// SPDX-License-Identifier: Apache-2.0
package org.lineageos.refresh.entry;

import android.app.Activity;
import android.hardware.display.DisplayManager;
import android.os.Bundle;
import android.provider.Settings;
import android.view.Display;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;

/**
 * The picker the Settings homepage tile opens: one radio row per selectable
 * value, auto first, then one per rate the panel reports at runtime with
 * Display.getSupportedModes() - no rate is written here, so a panel with
 * other rates lists them as they are. A choice writes the mode key the
 * service honours and closes the picker.
 */
public final class AdaptiveRefreshEntryActivity extends Activity {
    private String[] mValues;
    private int[] mRates;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        DisplayManager displays = (DisplayManager) getSystemService(DisplayManager.class);
        Display display = displays.getDisplay(Display.DEFAULT_DISPLAY);
        Display.Mode[] modes = display == null ? new Display.Mode[0] : display.getSupportedModes();
        mRates = ModePolicy.rates(modes);
        mValues = ModePolicy.values(mRates);

        int padding = (int) getResources().getDimension(R.dimen.picker_padding);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(padding, padding, padding, padding);

        TextView title = new TextView(this);
        title.setText(getString(R.string.picker_title));
        layout.addView(title);

        RadioGroup group = new RadioGroup(this);
        for (int i = 0; i < mValues.length; i++) {
            RadioButton button = new RadioButton(this);
            button.setId(i + 1);
            button.setText(label(mValues[i]));
            group.addView(button);
        }
        // The current choice is shown first: a check from the code also calls the
        // listener, which would write the value back and close the picker.
        group.check(ModePolicy.selection(
            Settings.System.getString(getContentResolver(), ModePolicy.MODE_KEY),
            mRates) + 1);
        group.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override
            public void onCheckedChanged(RadioGroup group2, int checkedId) {
                if (checkedId <= 0 || checkedId > mValues.length) {
                    return;
                }
                String value = mValues[checkedId - 1];
                if (!ModePolicy.selectable(value, mRates)) {
                    return;
                }
                Settings.System.putString(
                    getContentResolver(), ModePolicy.MODE_KEY, value);
                finish();
            }
        });
        layout.addView(group);
        setContentView(layout);
    }

    private String label(String value) {
        if (ModePolicy.AUTO.equals(value)) {
            return getString(R.string.auto_label);
        }
        return String.format(getString(R.string.rate_label), Integer.valueOf(value));
    }
}
