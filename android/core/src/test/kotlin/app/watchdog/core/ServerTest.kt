package app.watchdog.core

import org.json.JSONObject
import java.io.IOException
import java.nio.file.Files
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class ServerTest {
    private val jpg = byteArrayOf(-1, -40, -1, -32, 1, 2, 3)
    private val alert = Alert("Camera 3", "leopard", "", 0.8f, Detection("leopard", 0.8f, 0f, 0f, 1f, 1f), System.currentTimeMillis() / 1000.0)
    private fun tmp() = Files.createTempDirectory("up").toFile()

    @Test fun `keys only travel encrypted or inside the building`() {
        fun p(url: String) = ServerConfig(url, "k").problem()
        assertNull(p("https://hub.example.com")); assertNull(p("http://192.168.0.5:8800"))
        assertNotNull(p("http://hub.example.com")); assertNotNull(p("http://8.8.8.8")); assertNotNull(p("hub"))
    }

    @Test fun `alerts wait on disk while the server is away`() {
        val dir = tmp()
        val up = Uplink(dir, { ServerConfig("http://127.0.0.1:1", "k") }, "t")
        up.queueAlert("c1", alert, listOf(jpg))
        assertFalse(up.drain())
        assertEquals(SendState.UNREACHABLE, up.state)
        assertEquals(1, Uplink(dir, { null }, "t").waitingCount())
    }

    @Test fun `waiting alerts stay within the storage limit, newest kept`() {
        val dir = tmp()
        val up = Uplink(dir, { null }, "t", maxBytes = 5_000)
        repeat(12) { up.queueAlert("c$it", alert, listOf(ByteArray(1000))); Thread.sleep(2) }
        assertTrue(dir.listFiles()!!.sumOf { it.length() } <= 5_000)
        assertTrue(dir.listFiles()!!.any { it.extension == "json" && "\"camera_id\":\"c11\"" in it.readText() })
    }

    @Test fun `only our own codes are accepted`() {
        assertEquals(LinkCode(null, "12345678"), LinkCode.parse(" 1234 5678 "))
        assertEquals(LinkCode("https://dog.example.com", "12345678"), LinkCode.parse("https://dog.example.com/link?code=12345678"))
        assertEquals(LinkCode("http://192.168.0.5:8080", "12345678"), LinkCode.parse("http://192.168.0.5:8080/link?code=12345678"))
        for (bad in listOf("1234567", "hello", "https://x.com/pay?code=12345678", "http://x.com/link?code=12345678", "upi://pay?pa=x", "https://x.com/link?code=1234")) assertNull(LinkCode.parse(bad), bad)
    }

    /** Against a running test server: WATCHDOG_SERVER_TEST="https://server/link?code=12345678". Never use a live one. */
    @Test fun `the owner server accepts what we send`() {
        val code = LinkCode.parse(System.getenv("WATCHDOG_SERVER_TEST").orEmpty()) ?: return
        val linked = link(code.server!!, code.code, "Test phone", "t", PhoneKey.create().publicKey)
        assertTrue(linked.siteName.isNotEmpty())
        assertTrue(assertFailsWith<IOException> { link(code.server, code.code, "Test phone", "t", PhoneKey.create().publicKey) }.message!!.isNotEmpty()) // one use only
        val dir = tmp()
        var news: JSONObject? = null
        val up = Uplink(dir, { linked.config }, "t") { news = it }
        val phone = JSONObject("""{"rev":0,"cameras_total":1,"cameras":[{"id":"c1","name":"Gate","online":true,"on":true},{"id":"c2","name":"Pool","online":false,"on":false}],"battery":80,"charging":true,"temp_c":31.0}""")
        assertTrue(up.heartbeat(phone), "${up.state}")
        assertEquals(linked.siteName, news!!.getString("site_name"))
        up.queueHealth("Phone lost power", alert.time)
        up.queueAlert("c1", alert, listOf(jpg, jpg))
        up.queueAlert("c1", alert, listOf(jpg), test = true)
        assertTrue(up.drain(), "${up.state}")
        assertEquals(emptyList(), dir.list()!!.toList())
        assertTrue(up.cameraPhoto("c1", jpg), "${up.state}")
        val bad = Uplink(tmp(), { linked.config.copy(key = "wrong") }, "t")
        assertFalse(bad.heartbeat(phone))
        assertEquals(SendState.KEY_REFUSED, bad.state)
        println("server ok: ${code.server}")
    }
}
