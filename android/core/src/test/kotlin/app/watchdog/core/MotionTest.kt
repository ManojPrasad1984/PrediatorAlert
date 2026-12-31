package app.watchdog.core

import java.util.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class MotionTest {
    private val rnd = Random(1)
    private fun scene(blobX: Int? = null, size: Int = 14) = FloatArray(GREY_W * GREY_H) { i ->
        val x = i % GREY_W
        val y = i / GREY_W
        val inside = blobX != null && x in blobX until blobX + size && y in 90 until 90 + size
        (if (inside) 200f else 60f + (x / 20 % 2) * 60f) + rnd.nextGaussian().toFloat() * 1.5f
    }

    @Test fun `noise is not movement, a small animal is`() {
        val g = MotionGate()
        repeat(40) { g.moving(scene()) }
        assertFalse(g.moving(scene()))
        assertTrue(g.moving(scene(100)))
        assertFalse(MotionGate().let { m -> repeat(40) { m.moving(scene()) }; m.moving(scene(100, 4)) })
    }

    @Test fun `quiet scene is still checked every five seconds`() {
        val g = MotionGate()
        var t = 1000.0
        repeat(40) { g.shouldDetect(scene(), t); t += 1 / 3.0 }
        t += 10
        val checks = (0 until 90).count { g.shouldDetect(scene(), t + it / 3.0) }
        assertTrue(checks in 5..7, "$checks")
    }

    @Test fun `covering the camera is reported once`() {
        val c = CoverMonitor()
        repeat(30) { assertFalse(c.update(scene(), it.toDouble())) }
        val dark = FloatArray(GREY_W * GREY_H) { 5f }
        assertEquals(1, (30..60).count { c.update(dark, it.toDouble()) })
    }

    @Test fun `a camera checked too rarely is reported, a short hiccup is not`() {
        val p = Pace()
        var t = 100.0
        repeat(100) { p.checked(t); t += 0.4 }
        assertFalse(p.behind)
        repeat(3) { t += 5; p.checked(t) }
        repeat(100) { p.checked(t); t += 0.4 }
        assertFalse(p.behind)
        repeat(30) { p.checked(t); t += 4 }
        assertTrue(p.behind)
        assertTrue(p.seconds > 3)
        repeat(200) { p.checked(t); t += 0.4 }
        assertFalse(p.behind)
    }
}
