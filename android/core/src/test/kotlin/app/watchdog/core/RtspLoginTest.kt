package app.watchdog.core

import java.net.ServerSocket
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class RtspLoginTest {
    private val tries = AtomicInteger() // how often a password was sent
    private val server = ServerSocket(0)
    private val password = "p@ss:w/rd+1 %"

    init {
        thread(isDaemon = true) {
            while (!server.isClosed) try {
                server.accept().use { s ->
                    val r = s.getInputStream().bufferedReader()
                    while (true) {
                        val head = generateSequence { r.readLine() }.takeWhile { it.isNotEmpty() }.toList()
                        if (head.isEmpty()) break
                        val url = head[0].split(' ')[1]
                        val auth = head.find { it.startsWith("Authorization:") }
                        val challenge = "WWW-Authenticate: Digest realm=\"Login to X\", nonce=\"abc\"\r\n"
                        val good = RtspLogin.authorization(challenge, "admin", password, url)
                        if (auth != null) tries.incrementAndGet()
                        val answer = if (auth == "Authorization: $good") "RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n"
                        else "RTSP/1.0 401 Unauthorized\r\n${challenge}Content-Length: 3\r\n\r\nabc"
                        s.getOutputStream().write(answer.toByteArray())
                    }
                }
            } catch (_: Exception) {}
        }
    }

    @AfterTest fun close() = server.close()

    private fun url(pass: String, channel: Int = 1) =
        RtspUrl.recorder(RtspUrl.Brand.CP_PLUS, "127.0.0.1:${server.localPort}", "admin", pass, channel, true)

    @Test fun `right password with odd characters is accepted`() {
        assertEquals(Login.OK, LoginGuard(mutableSetOf()).check(url(password)))
    }

    @Test fun `wrong password is tried once for all channels, even after a restart`() {
        val saved = mutableSetOf<String>()
        val guard = LoginGuard(mutableSetOf()) { saved.clear(); saved += it }
        for (ch in 1..4) assertEquals(Login.REFUSED, guard.check(url("wrong", ch)))
        assertEquals(Login.REFUSED, LoginGuard(saved.toMutableSet()).check(url("wrong")))
        assertEquals(1, tries.get())
        assertTrue(saved.none { "wrong" in it })
        assertEquals(Login.OK, guard.check(url(password)))
    }

    @Test fun `nobody there is not a refusal`() {
        assertEquals(Login.UNREACHABLE, RtspLogin.check("rtsp://a:b@127.0.0.1:1/x", 500))
    }
}
