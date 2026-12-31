package app.watchdog.core

import java.time.ZoneId
import java.time.ZonedDateTime
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class RulesTest {
    private val ist = ZoneId.of("Asia/Kolkata")
    private fun at(h: Int, m: Int = 0) = ZonedDateTime.of(2026, 12, 31, h, m, 0, 0, ist).toEpochSecond().toDouble()
    private fun see(species: String, c: Float = 0.8f) = listOf(Detection(species, c, 0f, 0f, 9f, 9f))
    private fun watcher(vararg r: Rule) = RuleWatcher(r.toList(), zone = { ist })

    @Test fun `one wrong picture never alerts, three of five do, then it stays quiet`() {
        val w = watcher(Rule("leopard", 0.45f))
        val t = at(12)
        val script = listOf(true, false, false, true, false, true, true, true)
        val fired = script.mapIndexed { i, s -> w.update("c", if (s) see("leopard") else emptyList(), t + i / 3.0).size }
        assertEquals(listOf(0, 0, 0, 0, 0, 0, 1, 0), fired)
        assertEquals(0, w.update("c", see("leopard"), t + 100).size)
        for (i in 0..1) w.update("c", see("leopard"), t + 130 + i)
        assertTrue((0..4).sumOf { w.update("c", see("leopard"), t + 260 + it).size } == 1)
    }

    @Test fun `weak sightings, other animals and other cameras do not add up`() {
        val w = watcher(Rule("leopard", 0.45f))
        val t = at(12)
        assertEquals(0, (0..9).sumOf { w.update("c", see("leopard", 0.44f) + see("dog"), t + it).size })
        assertEquals(0, (0..3).sumOf { w.update("cam$it", see("leopard"), t + it).size })
    }

    @Test fun `night hours cross midnight and dwell time counts`() {
        val r = Rule("person", 0.5f, "Person", 22 * 60, 6 * 60, dwellSeconds = 3.0)
        assertTrue(r.armed(at(23), ist)); assertTrue(r.armed(at(5, 59), ist))
        assertFalse(r.armed(at(6), ist)); assertFalse(r.armed(at(21, 59), ist))
        val w = watcher(r)
        assertEquals(0, (0..20).sumOf { w.update("c", see("person"), at(12) + it).size })
        val fired = (0..12).map { w.update("c", see("person"), at(23) + it / 3.0).size }
        assertEquals(9, fired.indexOf(1))
    }
}
