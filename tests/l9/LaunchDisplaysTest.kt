// SPDX-License-Identifier: Apache-2.0
// L9: a Linux window opens on the display it was launched from, so the touch of the second screen
// (the bottom panel of the Thor) reaches the app it was meant for.
//
// Pure Kotlin, no Android: compiled against the pinned PcWayland core (core/src/.../LaunchDisplays.kt)
// and JUnit 4, the way the app's own core tests run.
package org.lineageos.pcwayland.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LaunchDisplaysTest {
    @Test
    fun aLaunchFromTheSecondDisplayOpensItsWindowThere() {
        val launches = LaunchDisplays()
        launches.expect("org.gnome.Evolution", 1, 1_000)
        assertEquals(1, launches.take("org.gnome.Evolution", 1_000))
    }

    @Test
    fun theOldestLaunchOfAnAppIsTheOneTaken() {
        val launches = LaunchDisplays()
        launches.expect("org.gnome.Evolution", 1, 0)
        launches.expect("org.gnome.Evolution", 0, 10)
        assertEquals(1, launches.take("org.gnome.Evolution", 10))
        assertEquals(0, launches.take("org.gnome.Evolution", 10))
    }

    @Test
    fun anotherAppsLaunchStaysWaiting() {
        val launches = LaunchDisplays()
        launches.expect("org.gnome.Evolution", 1, 0)
        assertNull(launches.take("org.kde.kate", 0))
        assertEquals(1, launches.take("org.gnome.Evolution", 0))
    }

    @Test
    fun aLaunchIsWaitedForUntilItsTtl() {
        val launches = LaunchDisplays(ttlMs = 1_000)
        launches.expect("org.gnome.Evolution", 1, 0)
        assertEquals(1, launches.take("org.gnome.Evolution", 1_000))
    }

    @Test
    fun aLaunchPastItsTtlIsForgotten() {
        val launches = LaunchDisplays(ttlMs = 1_000)
        launches.expect("org.gnome.Evolution", 1, 0)
        assertNull(launches.take("org.gnome.Evolution", 1_001))
    }

    @Test
    fun oneLaunchOpensOneWindow() {
        val launches = LaunchDisplays()
        launches.expect("org.gnome.Evolution", 1, 0)
        assertEquals(1, launches.take("org.gnome.Evolution", 0))
        assertNull(launches.take("org.gnome.Evolution", 0))
    }

    @Test
    fun aWindowNobodyLaunchedHasNoDisplay() {
        val launches = LaunchDisplays()
        launches.expect("org.gnome.Evolution", 1, 0)
        assertNull(launches.take(null, 0))
    }
}
