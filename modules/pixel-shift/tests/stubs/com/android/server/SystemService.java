// SPDX-License-Identifier: Apache-2.0
package com.android.server;

import android.content.Context;

public abstract class SystemService {
    public static final int PHASE_BOOT_COMPLETED = 1000;

    private final Context mContext;

    public SystemService(Context context) {
        mContext = context;
    }

    public final Context getContext() {
        return mContext;
    }

    public abstract void onStart();

    public void onBootPhase(int phase) {}
}
