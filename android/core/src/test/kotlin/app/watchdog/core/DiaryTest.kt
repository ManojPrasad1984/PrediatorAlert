package app.watchdog.core

import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse

class DiaryTest {
    private val file = File.createTempFile("diary", ".json").apply { delete(); deleteOnExit() }

    @Test fun `keeps entries until the server has them`() {
        val d = Diary(file)
        d.add(1.0, "camera", "r1-2 unreachable"); d.add(2.0, "camera", "r1-2 unreachable")
        d.add(3.0, "stats", "", mapOf("checks" to 7))
        assertEquals(listOf(2, 1), d.batch().objects().map { it.getInt("n") })
        d.add(4.0, "camera", "r1-2 unreachable") // while the others are on the way
        d.sent(false)
        assertEquals(3, Diary(file).batch().length())
        d.batch(); d.sent(true)
        assertEquals(0, Diary(file).batch().length())
    }

    @Test fun `is never too long, and tells no message of an error`() {
        val d = Diary(file)
        for (i in 1..510) d.add(i.toDouble(), "error", "$i")
        assertEquals(40, d.batch().length())
        assertEquals("11", d.batch().getJSONObject(0).getString("text"))
        d.clear()
        d.error(1.0, "crash", IllegalStateException("rtsp://admin:secret@192.168.0.11"))
        val s = d.batch().toString()
        assertFalse("secret" in s)
        assert("IllegalStateException at DiaryTest.kt:" in s) { s }
    }
}
