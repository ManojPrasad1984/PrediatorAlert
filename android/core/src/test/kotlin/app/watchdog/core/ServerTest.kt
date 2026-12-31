package app.watchdog.core

import java.io.File
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ServerTest {
    private val jpg = byteArrayOf(-1, -40, -1, -32, 1, 2, 3)
    private val alert = Alert("Camera 3", "leopard", "", 0.8f, Detection("leopard", 0.8f, 0f, 0f, 1f, 1f), System.currentTimeMillis() / 1000.0)
    private fun tmp() = Files.createTempDirectory("up").toFile()

    @Test fun `keys only travel encrypted or inside the building`() {
        fun p(url: String) = ServerConfig(url, "k", "", "x").problem()
        assertNull(p("https://hub.example.com")); assertNull(p("http://192.168.0.5:8800"))
        assertNotNull(p("http://hub.example.com")); assertNotNull(p("http://8.8.8.8")); assertNotNull(p("hub"))
    }

    @Test fun `alerts wait on disk while the server is away`() {
        val dir = tmp()
        val up = Uplink(dir, { ServerConfig("http://127.0.0.1:1", "k", "", "x") }, "t")
        up.queueAlert(1, alert, listOf(jpg))
        assertFalse(up.drain())
        assertEquals(SendState.UNREACHABLE, up.state)
        assertEquals(1, Uplink(dir, { null }, "t").waitingCount())
    }

    @Test fun `waiting alerts stay within the storage limit, newest kept`() {
        val dir = tmp()
        val up = Uplink(dir, { null }, "t", maxBytes = 5_000)
        repeat(12) { up.queueAlert(it.toLong(), alert, listOf(ByteArray(1000))); Thread.sleep(2) }
        assertTrue(dir.listFiles()!!.sumOf { it.length() } <= 5_000)
        assertTrue(dir.listFiles()!!.any { it.extension == "json" && "\"event_id\":11" in it.readText() })
    }

    /** Against the real servers: WATCHDOG_SERVER_TEST="url|key|siteId" (no siteId = central), several separated by spaces. */
    @Test fun `the real servers accept what we send`() {
        val targets = System.getenv("WATCHDOG_SERVER_TEST").orEmpty().split(' ').filter { it.isNotBlank() }
        for (t in targets) {
            val (url, key, site) = t.split('|')
            val dir = tmp()
            val up = Uplink(dir, { ServerConfig(url, key, site, "Test") }, "t")
            up.queueHealth("Phone lost power", alert.time)
            up.queueAlert(System.currentTimeMillis(), alert, listOf(jpg, jpg))
            assertTrue(up.drain(), "$url ${up.state}")
            assertEquals(emptyList(), dir.list()!!.toList())
            assertTrue(up.heartbeat(mapOf("Camera 3" to true, "Camera 4" to false), alert.time))
            val bad = Uplink(tmp(), { ServerConfig(url, "wrong", site, "Test") }, "t")
            assertFalse(bad.heartbeat(emptyMap(), alert.time))
            assertEquals(SendState.KEY_REFUSED, bad.state)
            println("server ok: $url")
        }
    }
}
