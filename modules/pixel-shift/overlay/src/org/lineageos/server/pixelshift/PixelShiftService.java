// SPDX-License-Identifier: Apache-2.0
package org.lineageos.server.pixelshift;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.hardware.display.DisplayManager;
import android.hardware.display.DisplayManagerInternal;
import android.os.Handler;
import android.view.Display;

import com.android.internal.os.BackgroundThread;
import com.android.server.LocalServices;
import com.android.server.SystemService;

/**
 * Moves the content of every panel by a few pixels over time, so that no OLED
 * pixel stays lit by the same static element. All state lives on one handler.
 *
 * The delay is counted in uptime: nothing wakes the device to shift a panel
 * that is off.
 */
public final class PixelShiftService extends SystemService {
    /** Largest offset on each axis, in pixels. */
    private static final int RADIUS_PX = 4;

    private final PixelShiftSchedule mSchedule = new PixelShiftSchedule(RADIUS_PX);
    private final Runnable mStep = this::step;
    private Handler mHandler;
    private DisplayManager mDisplayManager;
    private DisplayManagerInternal mDisplayManagerInternal;

    public PixelShiftService(Context context) {
        super(context);
    }

    @Override
    public void onStart() {
        // Publishes nothing: no binder interface, no permission, no notification.
    }

    @Override
    public void onBootPhase(int phase) {
        if (phase != PHASE_BOOT_COMPLETED) {
            return;
        }
        mHandler = BackgroundThread.getHandler();
        mDisplayManager = getContext().getSystemService(DisplayManager.class);
        mDisplayManagerInternal = LocalServices.getService(DisplayManagerInternal.class);
        getContext().registerReceiver(new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                stop();
            }
        }, new IntentFilter(Intent.ACTION_SHUTDOWN), null, mHandler);
        mHandler.postDelayed(mStep, PixelShiftSchedule.STEP_INTERVAL_MS);
    }

    private void step() {
        final long hold = mSchedule.advance();
        apply(mSchedule.x(), mSchedule.y());
        mHandler.postDelayed(mStep, hold);
    }

    private void stop() {
        mHandler.removeCallbacks(mStep);
        apply(0, 0);
    }

    /** Enumerated at each call: panels may appear or disappear. */
    private void apply(int x, int y) {
        for (Display display : mDisplayManager.getDisplays()) {
            // Virtual and overlay displays (recording, cast) are not panels.
            final int type = display.getType();
            if (type != Display.TYPE_VIRTUAL && type != Display.TYPE_OVERLAY) {
                mDisplayManagerInternal.setDisplayOffsets(display.getDisplayId(), x, y);
            }
        }
    }
}
