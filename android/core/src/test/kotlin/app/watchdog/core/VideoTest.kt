package app.watchdog.core

import java.io.File
import kotlin.concurrent.thread
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class VideoTest {
    private fun rtp(seq: Int, ts: Int, end: Boolean, vararg payload: Int) = byteArrayOf(
        0x80.toByte(), (96 or if (end) 0x80 else 0).toByte(), (seq shr 8).toByte(), seq.toByte(),
        (ts shr 24).toByte(), (ts shr 16).toByte(), (ts shr 8).toByte(), ts.toByte(), 0, 0, 0, 1,
    ) + payload.map { it.toByte() }.toByteArray()

    private fun run(codec: Codec, vararg packets: ByteArray): List<VideoPicture> {
        val got = mutableListOf<VideoPicture>()
        Depacketizer(codec) { got += it }.let { d -> packets.forEach(d::packet) }
        return got
    }

    @Test fun `pictures are put together and start with a key picture`() {
        val got = run(
            Codec.H264,
            rtp(1, 100, true, 0x41, 9), // before any key picture: useless
            rtp(2, 200, false, 0x18, 0, 2, 0x67, 5, 0, 2, 0x68, 6), // both parameter sets in one packet
            rtp(3, 200, false, 0x7C, 0x85, 1, 2), rtp(4, 200, true, 0x7C, 0x45, 3), // key picture in two pieces
            rtp(5, 300, true, 0x41, 7),
            rtp(7, 400, true, 0x41, 8), // one packet missing: wait for the next key picture
            rtp(8, 500, true, 0x41, 8),
            rtp(9, 600, true, 0x65, 8),
        )
        assertEquals(listOf(true, false, true), got.map { it.key })
        assertEquals(listOf<Byte>(0, 0, 0, 1, 0x67, 5, 0, 0, 0, 1, 0x68, 6, 0, 0, 0, 1, 0x65, 1, 2, 3), got[0].data.toList())
        assertEquals(2, Depacketizer.parameterSets(Codec.H264, got[0].data).size)
    }

    @Test fun `H265 pieces are put together`() {
        val got = run(Codec.H265, rtp(1, 1, false, 0x40, 1, 7), rtp(2, 1, false, 0x62, 1, 0x93, 5), rtp(3, 1, true, 0x62, 1, 0x53, 6))
        assertEquals(listOf<Byte>(0, 0, 0, 1, 0x40, 1, 7, 0, 0, 0, 1, 0x26, 1, 5, 6), got.single().data.toList())
        assertTrue(got.single().key)
    }

    @Test fun `picture size is read from the video`() {
        val samples = listOf(
            Triple(Codec.H264, "Z2QAKKzZQHgCJ+XARAAAAwAEAAADACg8YMZY", 1920 to 1080),
            Triple(Codec.H264, "Z2QAFqzZQLASbARAAAADAEAAAAMCg8WLZYA=", 704 to 576),
            Triple(Codec.H264, "Z2QAMqzZQCgAtbARAAADAAEAAAMACg8YMZY=", 2560 to 1440),
            Triple(Codec.H265, "QgEBAWAAAAMAkAAAAwAAAwB4oAPAgBDlllZpJMrwFoCAAAADAIAAAAMChA==", 1920 to 1080),
            Triple(Codec.H265, "QgEBAWAAAAMAkAAAAwAAAwCWoAFQIAXxZZWaSTK8BaAgAAADACAAAAMAoQ==", 2688 to 1520),
        )
        for ((codec, sps, size) in samples) {
            assertEquals(size, pictureSize(codec, listOf(RtspClient.START + java.util.Base64.getDecoder().decode(sps))))
        }
        assertEquals(null, pictureSize(Codec.H264, listOf(RtspClient.START + byteArrayOf(0x67, 1))))
    }

    @Test fun `old pictures are skipped until a fresh key picture`() {
        val g = LagGuard()
        fun at(t: Double, delay: Double, key: Boolean) = g.skip(VideoPicture(ByteArray(0), key, t), t + 1000 + delay)
        assertFalse(at(1.0, 0.1, true)); assertFalse(at(2.0, 2.0, false))
        assertTrue(at(3.0, 4.0, false)); assertTrue(at(4.0, 0.2, false)); assertFalse(at(5.0, 0.2, true))
    }

    /** Against a real RTSP server: WATCHDOG_RTSP_TEST=url|file, writes 60 pictures to the file for FFmpeg to check. */
    @Test fun `a real server plays`() {
        val (url, file) = System.getenv("WATCHDOG_RTSP_TEST").orEmpty().split('|').takeIf { it.size == 2 } ?: return
        val client = LoginGuard(mutableSetOf()).open(url)
        var n = 0
        File(file).outputStream().use { out ->
            client.parameterSets.forEach(out::write)
            try { client.play { out.write(it.data); if (++n == 60) client.close() } } catch (_: java.io.IOException) {}
        }
        assertTrue(n >= 60, "$n")
        println("rtsp ok: ${client.codec}, $n pictures")
    }
}
