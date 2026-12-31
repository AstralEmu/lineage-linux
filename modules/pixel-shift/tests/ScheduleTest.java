// SPDX-License-Identifier: Apache-2.0
package org.lineageos.server.pixelshift;

public final class ScheduleTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    public static void main(String[] args) {
        final PixelShiftSchedule schedule = new PixelShiftSchedule(4);
        final int[][] refresh = {{8, 0}, {0, 8}, {-8, 0}, {0, -8}};
        for (int round = 0; round < 3; round++) {
            // The step that starts a refresh is counted in the four hours.
            final int walk = PixelShiftSchedule.STEPS_PER_REFRESH - 1;
            for (int i = 0; i < walk; i++) {
                check(schedule.advance() == PixelShiftSchedule.STEP_INTERVAL_MS, "walk " + i);
                check(Math.abs(schedule.x()) <= 4 && Math.abs(schedule.y()) <= 4, "bounded");
            }
            for (int[] want : refresh) {
                check(schedule.advance() == PixelShiftSchedule.REFRESH_HOLD_MS, "refresh hold");
                check(schedule.x() == want[0] && schedule.y() == want[1], "refresh position");
            }
            check(schedule.advance() == PixelShiftSchedule.STEP_INTERVAL_MS, "walk resumes");
            check(Math.abs(schedule.x()) <= 4 && Math.abs(schedule.y()) <= 4, "back in bounds");
        }
        check(PixelShiftSchedule.STEPS_PER_REFRESH == 240, "every four hours");
    }
}
