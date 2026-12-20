// SPDX-License-Identifier: Apache-2.0
package org.lineageos.server.pixelshift;

import java.util.HashSet;
import java.util.Set;

public final class PathTest {
    private static void check(boolean ok, String message) {
        if (!ok) {
            throw new AssertionError(message);
        }
    }

    public static void main(String[] args) {
        for (int radius = 1; radius <= 6; radius++) {
            final PixelShiftPath path = new PixelShiftPath(radius);
            check(path.x() == 0 && path.y() == 0, "starts at the centre");
            final int side = 2 * radius + 1;
            final Set<String> seen = new HashSet<>();
            int x = 0;
            int y = 0;
            // Long enough for several full up and down sweeps.
            for (int i = 0; i < 8 * side * side; i++) {
                path.advance();
                check(Math.abs(path.x()) <= radius && Math.abs(path.y()) <= radius, "bounded");
                check(Math.abs(path.x() - x) + Math.abs(path.y() - y) <= 1, "one pixel at a time");
                x = path.x();
                y = path.y();
                seen.add(x + "," + y);
            }
            check(seen.size() == side * side, "radius " + radius + " covers " + seen.size());
        }
        try {
            new PixelShiftPath(0);
            check(false, "radius 0 accepted");
        } catch (IllegalArgumentException expected) {
            check(expected.getMessage().contains("0"), "message names the radius");
        }
    }
}
