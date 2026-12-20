// SPDX-License-Identifier: Apache-2.0
package android.content;

import android.os.Handler;

public abstract class Context {
    public abstract <T> T getSystemService(Class<T> type);

    public abstract Intent registerReceiver(BroadcastReceiver receiver, IntentFilter filter,
            String permission, Handler handler);
}
