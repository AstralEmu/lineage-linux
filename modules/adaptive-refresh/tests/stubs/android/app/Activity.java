// SPDX-License-Identifier: Apache-2.0
package android.app;

import android.content.Context;
import android.os.Bundle;
import android.view.View;

/** Test stub of the platform Activity. */
public class Activity extends Context {
    protected void onCreate(Bundle savedInstanceState) {
    }

    public void setContentView(View view) {
    }

    public int finishCount;

    public void finish() {
        finishCount++;
    }
}
