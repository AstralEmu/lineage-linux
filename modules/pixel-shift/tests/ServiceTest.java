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

import java.util.ArrayList;
import java.util.List;

public final class ServiceTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    public static void main(String[] args) {
        final DisplayManager displays = new DisplayManager();
        final List<String> calls = new ArrayList<>();
        LocalServices.addService(DisplayManagerInternal.class, new DisplayManagerInternal() {
            @Override
            public void setDisplayOffsets(int displayId, int x, int y) {
                calls.add(displayId + ":" + x + "," + y);
            }
        });
        final BroadcastReceiver[] receiver = new BroadcastReceiver[1];
        final Context context = new Context() {
            @Override
            public <T> T getSystemService(Class<T> type) {
                return type.cast(displays);
            }

            @Override
            public Intent registerReceiver(BroadcastReceiver r, IntentFilter filter,
                    String permission, Handler handler) {
                check(Intent.ACTION_SHUTDOWN.equals(filter.action), "shutdown only");
                receiver[0] = r;
                return null;
            }
        };
        final PixelShiftService service = new PixelShiftService(context);
        final Handler handler = BackgroundThread.getHandler();
        service.onStart();
        service.onBootPhase(SystemService.PHASE_BOOT_COMPLETED - 1);
        check(handler.pending == null && receiver[0] == null, "nothing before boot completed");
        service.onBootPhase(SystemService.PHASE_BOOT_COMPLETED);
        check(handler.delays.get(0) == PixelShiftSchedule.STEP_INTERVAL_MS, "first delay");

        displays.displays = new Display[] {
            new Display(0, Display.TYPE_INTERNAL),
            new Display(3, Display.TYPE_EXTERNAL),
            new Display(5, Display.TYPE_VIRTUAL),
            new Display(6, Display.TYPE_OVERLAY),
        };
        handler.pending.run();
        check(calls.equals(List.of("0:1,0", "3:1,0")), "panels only: " + calls);
        check(handler.delays.size() == 2, "rescheduled");

        // A panel that appears later is picked up at the next step.
        displays.displays = new Display[] {new Display(9, Display.TYPE_INTERNAL)};
        calls.clear();
        handler.pending.run();
        check(calls.equals(List.of("9:2,0")), "enumerated at each step: " + calls);

        calls.clear();
        receiver[0].onReceive(context, new Intent());
        check(calls.equals(List.of("9:0,0")), "centred on shutdown: " + calls);
        check(handler.pending == null, "walk stopped");
    }
}
