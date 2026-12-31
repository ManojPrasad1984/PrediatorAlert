package app.watchdog.core

import java.net.InetAddress
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

class FinderTest {
    @Test fun `asks and understands CP PLUS and Dahua`() {
        val q = Finder.dahuaQuestion()
        assertEquals(q.size - 32, q[16].toInt())
        assertEquals("DHIP", String(q, 4, 4))
        val json = """{"mac":"aa:bb","method":"client.notifyDevInfo","params":{"deviceInfo":{"DeviceType":"CP-UVR-0401E1","VideoInputChannels":4,"RemoteVideoInputChannels":1}}}"""
        assertEquals(Found("192.168.0.11", RtspUrl.Brand.CP_PLUS, "CP-UVR-0401E1", 5), Finder.dahuaAnswer("192.168.0.11", ByteArray(32) + "$json\n".toByteArray()))
        assertNull(Finder.dahuaAnswer("1.2.3.4", q)); assertNull(Finder.dahuaAnswer("1.2.3.4", ByteArray(3)))
    }

    @Test fun `understands Hikvision and ONVIF`() {
        val h = "<ProbeMatch><DeviceDescription>DS-7204</DeviceDescription><AnalogChannelNum>4</AnalogChannelNum><DigitalChannelNum>0</DigitalChannelNum></ProbeMatch>"
        assertEquals(Found("10.0.0.2", RtspUrl.Brand.HIKVISION, "DS-7204", 4), Finder.hikvisionAnswer("10.0.0.2", h.toByteArray()))
        val o = "<d:ProbeMatches><d:Scopes>onvif://www.onvif.org/name/Dahua onvif://www.onvif.org/hardware/IPC%2DHFW</d:Scopes></d:ProbeMatches>"
        assertEquals(Found("10.0.0.3", RtspUrl.Brand.CP_PLUS, "Dahua IPC-HFW"), Finder.onvifAnswer("10.0.0.3", o.toByteArray()))
    }

    @Test fun `searches the phone's own network`() {
        val n = Finder.neighbours(InetAddress.getByName("192.168.0.7"))
        assertEquals(253, n.size); assertEquals("192.168.0.1", n.first())
    }

    /** With a recorder on this computer: WATCHDOG_FIND_TEST="user|password". */
    @Test fun `finds a recorder and lists its cameras`() {
        val (user, password) = System.getenv("WATCHDOG_FIND_TEST")?.takeIf { it.isNotEmpty() }?.split('|') ?: return
        val found = Finder.find(InetAddress.getByName("127.0.0.77"), 2.0)
        println("found $found")
        val c = listChannels(LoginGuard(mutableSetOf()), listOf(RtspUrl.Brand.HIKVISION, RtspUrl.Brand.CP_PLUS), found.first().host, user, password, 0)
        println("cameras ${c.brand} ${c.numbers.size}")
        assertEquals(Login.OK, c.login); assertEquals(RtspUrl.Brand.CP_PLUS, c.brand)
        val refused = mutableSetOf<String>()
        assertEquals(Login.REFUSED, listChannels(LoginGuard(refused), RtspUrl.Brand.entries, found.first().host, user, "wrong", 0).login)
        assertEquals(1, refused.size)
    }

    @Test fun `takes apart the address of any other camera`() {
        val p = RtspUrl.parts("rtsp://me:p%40ss@10.0.0.5:8554/live/ch0?x=1")!!
        assertEquals(listOf("10.0.0.5:8554", "/live/ch0?x=1", "me", "p@ss"), listOf(p.host, p.path, p.user, p.password))
        assertEquals("/", RtspUrl.parts("rtsp://10.0.0.5")!!.path); assertNull(RtspUrl.parts("192.168.0.11"))
    }
}
