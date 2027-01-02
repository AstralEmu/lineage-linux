// SPDX-License-Identifier: Apache-2.0
// L71: a Linux window never sits under the Android status bar or the taskbar.
//
// Pure Kotlin, no Android: compiled against the patched PcWayland core (SystemBarInsets.kt) and
// JUnit 4. The Activity gives its content the padding this computes from the insets Android reports.
package org.lineageos.pcwayland.core

import org.junit.Assert.assertEquals
import org.junit.Test

class SystemBarInsetsTest {
    @Test
    fun aVisibleStatusBarAndTaskbarPushTheContentOut() {
        val status = SystemBarInsets.Padding(0, 56, 0, 0)
        val taskbar = SystemBarInsets.Padding(0, 0, 0, 96)
        assertEquals(SystemBarInsets.Padding(0, 56, 0, 96), SystemBarInsets.padding(status, taskbar))
    }

    @Test
    fun aHiddenBarLeavesTheWholeWindowToTheClient() {
        assertEquals(SystemBarInsets.NONE, SystemBarInsets.padding(SystemBarInsets.NONE, SystemBarInsets.NONE))
        assertEquals(SystemBarInsets.NONE, SystemBarInsets.padding())
    }

    @Test
    fun overlappingInsetsTakeTheLargerSideNotTheirSum() {
        val bars = SystemBarInsets.Padding(0, 56, 0, 0)
        val cutout = SystemBarInsets.Padding(10, 80, 10, 0)
        assertEquals(SystemBarInsets.Padding(10, 80, 10, 0), SystemBarInsets.padding(bars, cutout))
    }

    @Test
    fun aNegativeInsetIsNoPadding() {
        assertEquals(SystemBarInsets.NONE, SystemBarInsets.padding(SystemBarInsets.Padding(-5, -1, -2, -3)))
    }
}
