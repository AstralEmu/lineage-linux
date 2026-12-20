// SPDX-License-Identifier: Apache-2.0
package android.os;

import java.util.ArrayList;
import java.util.List;

/** Records the posted delays; the test runs the pending runnable itself. */
public class Handler {
    public final List<Long> delays = new ArrayList<>();
    public Runnable pending;

    public boolean postDelayed(Runnable runnable, long delay) {
        pending = runnable;
        delays.add(delay);
        return true;
    }

    public void removeCallbacks(Runnable runnable) {
        if (pending == runnable) {
            pending = null;
        }
    }
}
