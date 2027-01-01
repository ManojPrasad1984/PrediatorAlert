package app.watchdog.core

import kotlin.test.Test
import kotlin.test.assertEquals

class ProblemsTest {
    private val fine = PhoneFacts(90, true, 30f, -55, false, 5000)
    private fun Problems.keys(t: Double, f: PhoneFacts): String { phone(t, f); endRound(); return now.joinToString { "${it.key}:${it.level}" } }

    @Test fun `tells early, and does not flicker`() {
        val p = Problems()
        assertEquals("", p.keys(0.0, fine))
        assertEquals("", p.keys(10.0, fine.copy(plugged = false))) // somebody moves the plug
        assertEquals("", p.keys(20.0, fine))
        assertEquals("", p.keys(30.0, fine.copy(plugged = false)))
        assertEquals("power:BAD", p.keys(91.0, fine.copy(plugged = false)))
        assertEquals(30.0, p.now[0].since)
        assertEquals("power:BAD, battery:BAD, battery_last:BAD", p.keys(95.0, fine.copy(plugged = false, percent = 9)))
        assertEquals("", p.keys(99.0, fine.copy(percent = 9)))
        assertEquals("heat:WARN", p.keys(100.0, fine.copy(temperature = 44f)))
        assertEquals("heat:BAD", p.keys(101.0, fine.copy(temperature = 48f)))
        assertEquals("heat:BAD", p.keys(102.0, fine.copy(temperature = 43f)))
        assertEquals("", p.keys(103.0, fine.copy(temperature = 41f)))
        assertEquals("storage:WARN", p.keys(104.0, fine.copy(freeMb = 400)))
        assertEquals("storage:WARN", p.keys(105.0, fine.copy(freeMb = 550)))
    }

    @Test fun `a removed camera takes its problem along`() {
        val p = Problems()
        p.set(0.0, "camera:a", Level.BAD, "x"); p.endRound()
        assertEquals(1, p.now.size)
        p.endRound()
        assertEquals(0, p.now.size)
    }
}
