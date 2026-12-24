// SPDX-License-Identifier: Apache-2.0
package com.android.internal.os;

import android.os.Handler;

public final class BackgroundThread {
    public static final Handler HANDLER = new Handler();

    public static Handler getHandler() {
        return HANDLER;
    }
}
