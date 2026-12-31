package app.watchdog.core

import java.io.BufferedInputStream
import java.io.EOFException
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.Base64

enum class Codec { H264, H265 }

/** One compressed picture, ready for a decoder (Annex B). [time] is the camera's clock in seconds. */
class VideoPicture(val data: ByteArray, val key: Boolean, val time: Double)

/**
 * Video from a recorder or IP camera: RTSP with the video inside the same TCP connection.
 * Addresses of tracks are built the way FFmpeg does it, because that is what the recorders are
 * known to accept: CP PLUS and Dahua keep "?channel=1&subtype=0" in the middle of them.
 */
class RtspClient private constructor(private val socket: Socket, private val url: String, private val auth: Auth?) : AutoCloseable {
    private val input = BufferedInputStream(socket.getInputStream(), 1 shl 16)
    private var seq = 0
    private var session: String? = null
    private var base = url
    lateinit var codec: Codec; private set
    /** Parameter sets from the description, each with a start code. May be empty: then they come with the video. */
    var parameterSets: List<ByteArray> = emptyList(); private set

    private class Reply(val code: Int, val headers: Map<String, String>, val body: String)

    private class Auth(val user: String, val password: String) {
        var challenge: String? = null
        private var count = 0

        fun header(method: String, url: String): String? {
            val c = challenge ?: return null
            if (!c.startsWith("Digest", true)) {
                return "Basic " + Base64.getEncoder().encodeToString("$user:$password".toByteArray())
            }
            return digest(c, user, password, method, url, ++count)
        }
    }

    private fun describe(): Login {
        var r = request("DESCRIBE", url, "Accept: application/sdp")
        if (r.code == 401 && auth != null) {
            auth.challenge = r.headers["www-authenticate"] ?: "Basic"
            r = request("DESCRIBE", url, "Accept: application/sdp") // the only time the password can be wrong
        }
        when (r.code) {
            200 -> Unit
            401, 403 -> return Login.REFUSED
            404 -> return Login.NO_CAMERA
            else -> return Login.UNKNOWN
        }
        base = r.headers["content-base"] ?: r.headers["content-location"] ?: url
        val track = parse(r.body) ?: return Login.UNKNOWN
        val setup = request("SETUP", track, "Transport: RTP/AVP/TCP;unicast;interleaved=0-1")
        if (setup.code != 200) return Login.UNKNOWN
        session = setup.headers["session"]?.substringBefore(';')?.trim()
        return Login.OK
    }

    /** Finds the video in the description and returns its address. */
    private fun parse(sdp: String): String? {
        val parts = sdp.replace("\r", "").split(Regex("(?m)^(?=m=)"))
        val video = parts.drop(1).find { it.startsWith("m=video") } ?: return null
        fun attribute(text: String, name: String) = Regex("(?m)^a=$name:(.*)$").find(text)?.groupValues?.get(1)?.trim()
        attribute(parts[0], "control")?.takeIf { it.startsWith("rtsp://", true) }?.let { base = it }
        val map = attribute(video, "rtpmap").orEmpty().uppercase()
        codec = when {
            "H264" in map -> Codec.H264
            "H265" in map || "HEVC" in map -> Codec.H265
            else -> return null
        }
        val fmtp = attribute(video, "fmtp").orEmpty()
        parameterSets = listOf("sprop-vps", "sprop-sps", "sprop-pps", "sprop-parameter-sets").flatMap { key ->
            Regex("""$key=([^;\s]+)""").find(fmtp)?.groupValues?.get(1)?.split(',').orEmpty()
        }.mapNotNull { try { START + Base64.getDecoder().decode(it) } catch (_: IllegalArgumentException) { null } }.filter { it.size > 4 }
        val control = attribute(video, "control") ?: return base
        return when {
            control.startsWith("rtsp://", true) -> control
            control == "*" || control.isEmpty() -> base
            else -> base.trimEnd('/') + "/" + control
        }
    }

    /** Plays until the connection ends or [close] is called from another thread. Always ends with an exception. */
    fun play(onPicture: (VideoPicture) -> Unit) {
        val r = request("PLAY", base, "Range: npt=0.000-")
        if (r.code != 200) throw IOException("PLAY ${r.code}")
        val unpack = Depacketizer(codec, onPicture)
        var alive = System.nanoTime()
        while (true) {
            when (val b = input.read()) {
                -1 -> throw EOFException()
                '$'.code -> {
                    val channel = input.read()
                    val size = (input.read() shl 8) or input.read()
                    if (size < 0) throw EOFException()
                    val packet = exactly(size)
                    if (channel == 0) unpack.packet(packet)
                }
                else -> if (b == 'R'.code) reply(b) // the answer to a keep-alive
            }
            if (System.nanoTime() - alive > 25_000_000_000L) { // recorders hang up after a minute of silence
                alive = System.nanoTime()
                send("OPTIONS", base, null)
            }
        }
    }

    private fun exactly(n: Int): ByteArray {
        val out = ByteArray(n)
        var have = 0
        while (have < n) {
            val got = input.read(out, have, n - have)
            if (got < 0) throw EOFException()
            have += got
        }
        return out
    }

    private fun request(method: String, target: String, header: String): Reply {
        send(method, target, header)
        while (true) { // some recorders already send video before they answer
            when (val b = input.read()) {
                -1 -> throw EOFException()
                '$'.code -> {
                    input.read()
                    exactly((input.read() shl 8) or input.read())
                }
                'R'.code -> return reply(b)
            }
        }
    }

    private fun send(method: String, target: String, header: String?) {
        val text = buildString {
            append("$method $target RTSP/1.0\r\nCSeq: ${++seq}\r\nUser-Agent: WatchDog\r\n")
            auth?.header(method, target)?.let { append("Authorization: $it\r\n") }
            session?.let { append("Session: $it\r\n") }
            header?.let { append("$it\r\n") }
            append("\r\n")
        }
        socket.getOutputStream().run { write(text.toByteArray()); flush() }
    }

    private fun reply(first: Int): Reply {
        val head = StringBuilder().append(first.toChar())
        while (!head.endsWith("\r\n\r\n")) {
            val c = input.read()
            if (c < 0 || head.length > 16_384) throw EOFException()
            head.append(c.toChar())
        }
        val lines = head.trimEnd().split("\r\n")
        val headers = HashMap<String, String>()
        for (l in lines.drop(1)) {
            val name = l.substringBefore(':').trim().lowercase()
            val value = l.substringAfter(':', "").trim()
            // Offered both ways, the password is sent as a digest, not in the clear.
            if (name != "www-authenticate" || headers[name]?.startsWith("Digest", true) != true) headers[name] = value
        }
        val length = headers["content-length"]?.toIntOrNull()?.coerceIn(0, 262_144) ?: 0
        return Reply(lines[0].split(' ').getOrNull(1)?.toIntOrNull() ?: 0, headers, String(exactly(length)))
    }

    override fun close() {
        try { socket.close() } catch (_: IOException) {}
    }

    companion object {
        internal val START = byteArrayOf(0, 0, 0, 1)

        /** Connects, logs in with at most one try of the password, and gets ready to play. */
        fun open(url: String, connectMs: Int = 4000, readMs: Int = 10_000): RtspClient {
            val u = try { URI(url) } catch (_: Exception) { throw CameraException(Login.UNKNOWN) }
            if (!u.scheme.equals("rtsp", true) || u.host == null) throw CameraException(Login.UNKNOWN)
            val port = if (u.port > 0) u.port else 554
            val plain = "rtsp://${u.host}:$port${u.rawPath}" + (u.rawQuery?.let { "?$it" } ?: "")
            val auth = u.rawUserInfo?.let { Auth(decode(it.substringBefore(':')), decode(it.substringAfter(':', ""))) }
            val socket = Socket()
            val client = try {
                socket.connect(InetSocketAddress(u.host, port), connectMs)
                socket.soTimeout = readMs
                RtspClient(socket, plain, auth)
            } catch (_: IOException) {
                socket.close()
                throw CameraException(Login.UNREACHABLE)
            }
            val login = try { client.describe() } catch (_: IOException) { Login.UNREACHABLE }
            if (login != Login.OK) {
                client.close()
                throw CameraException(login)
            }
            return client
        }

        private fun decode(s: String) = URLDecoder.decode(s.replace("+", "%2B"), "UTF-8")

        internal fun digest(challenge: String, user: String, password: String, method: String, url: String, count: Int): String {
            val f = Regex("""(\w+)=(?:"([^"]*)"|([^\s,]+))""").findAll(challenge)
                .associate { it.groupValues[1].lowercase() to it.groupValues[2] + it.groupValues[3] }
            val realm = f["realm"].orEmpty()
            val nonce = f["nonce"].orEmpty()
            val sha = f["algorithm"].equals("SHA-256", true)
            fun h(s: String) = hex(MessageDigest.getInstance(if (sha) "SHA-256" else "MD5").digest(s.toByteArray()))
            val a1 = h("$user:$realm:$password")
            val a2 = h("$method:$url")
            val start = "Digest username=\"$user\", realm=\"$realm\", nonce=\"$nonce\", uri=\"$url\""
            val extra = (f["opaque"]?.let { ", opaque=\"$it\"" } ?: "") + (f["algorithm"]?.let { ", algorithm=$it" } ?: "")
            if (f["qop"]?.split(',')?.any { it.trim() == "auth" } != true) return "$start, response=\"${h("$a1:$nonce:$a2")}\"$extra"
            val nc = "%08x".format(count)
            val cnonce = "%016x".format(java.util.concurrent.ThreadLocalRandom.current().nextLong())
            return "$start, response=\"${h("$a1:$nonce:$nc:$cnonce:auth:$a2")}\", qop=auth, nc=$nc, cnonce=\"$cnonce\"$extra"
        }
    }
}

/** Puts the pieces of a picture from RTP packets together again (RFC 6184 and RFC 7798). */
class Depacketizer(private val codec: Codec, private val onPicture: (VideoPicture) -> Unit) {
    private var out = java.io.ByteArrayOutputStream(1 shl 16)
    private var key = false
    private var hasVideo = false
    private var broken = true // until the first whole key picture
    private var lost = false
    private var lastSeq = -1
    private var stamp = 0L
    private var wraps = 0L
    private var started = false

    fun packet(p: ByteArray) {
        if (p.size < 12 || (p[0].toInt() and 0xC0) != 0x80) return
        val seq = u16(p, 2)
        val ts = (u16(p, 4).toLong() shl 16) or u16(p, 6).toLong()
        var from = 12 + (p[0].toInt() and 15) * 4
        if (p[0].toInt() and 0x10 != 0) {
            if (p.size < from + 4) return
            from += 4 + u16(p, from + 2) * 4
        }
        val to = if (p[0].toInt() and 0x20 != 0) p.size - (p.last().toInt() and 255) else p.size
        if (started && ts != stamp) finish()
        if (started && ts < stamp && stamp - ts > 0x7FFFFFFF) wraps += 0x100000000L
        if (lastSeq >= 0 && seq != (lastSeq + 1 and 0xFFFF)) lost = true
        lastSeq = seq
        stamp = ts
        started = true
        if (to - from >= (if (codec == Codec.H264) 1 else 2)) if (codec == Codec.H264) h264(p, from, to) else h265(p, from, to)
        if (p[1].toInt() and 0x80 != 0) finish()
    }

    private fun h264(p: ByteArray, from: Int, to: Int) {
        when (val type = p[from].toInt() and 31) {
            in 1..23 -> nal(p, from, to)
            24 -> several(p, from + 1, to)
            28 -> if (to - from > 2) {
                val h = p[from + 1].toInt()
                if (h and 0x80 != 0) begin(byteArrayOf(((p[from].toInt() and 0xE0) or (h and 31)).toByte()))
                out.write(p, from + 2, to - from - 2)
            }
            else -> if (type > 0) lost = true
        }
    }

    private fun h265(p: ByteArray, from: Int, to: Int) {
        when ((p[from].toInt() shr 1) and 63) {
            48 -> several(p, from + 2, to)
            49 -> if (to - from > 3) {
                val h = p[from + 2].toInt()
                if (h and 0x80 != 0) begin(byteArrayOf(((p[from].toInt() and 0x81) or ((h and 63) shl 1)).toByte(), p[from + 1]))
                out.write(p, from + 3, to - from - 3)
            }
            else -> nal(p, from, to)
        }
    }

    private fun several(p: ByteArray, start: Int, to: Int) {
        var i = start
        while (i + 2 < to) {
            val n = u16(p, i)
            if (n == 0 || i + 2 + n > to) { lost = true; return }
            nal(p, i + 2, i + 2 + n)
            i += 2 + n
        }
    }

    private fun nal(p: ByteArray, from: Int, to: Int) {
        begin(p.copyOfRange(from, minOf(to, from + 2)))
        if (to > from + 2) out.write(p, from + 2, to - from - 2)
    }

    private fun begin(head: ByteArray) {
        val type = nalType(codec, head[0])
        if (isKey(codec, type)) key = true
        if (if (codec == Codec.H264) type in 1..5 else type < 32) hasVideo = true
        out.write(RtspClient.START)
        out.write(head)
    }

    private fun finish() {
        if (!hasVideo) return // parameter sets sent on their own belong to the next picture
        if (lost) broken = true
        if (key && !lost) broken = false
        if (!broken) onPicture(VideoPicture(out.toByteArray(), key, (wraps + stamp) / 90_000.0))
        out.reset()
        key = false
        hasVideo = false
        lost = false
    }

    private fun u16(p: ByteArray, i: Int) = ((p[i].toInt() and 255) shl 8) or (p[i + 1].toInt() and 255)

    companion object {
        fun nalType(codec: Codec, first: Byte) = if (codec == Codec.H264) first.toInt() and 31 else (first.toInt() shr 1) and 63
        private fun isKey(codec: Codec, type: Int) = if (codec == Codec.H264) type == 5 else type in 16..21

        /** Parameter sets inside a picture, each with a start code. */
        fun parameterSets(codec: Codec, data: ByteArray): List<ByteArray> {
            val starts = (0..data.size - 5).filter { data[it].toInt() == 0 && data[it + 1].toInt() == 0 && data[it + 2].toInt() == 0 && data[it + 3].toInt() == 1 }
            return starts.mapIndexed { i, s -> data.copyOfRange(s, starts.getOrElse(i + 1) { data.size }) }.filter {
                val t = nalType(codec, it[4])
                if (codec == Codec.H264) t == 7 || t == 8 else t in 32..34
            }
        }
    }
}

/**
 * Notices when pictures wait longer and longer before they are decoded. An alert about a leopard
 * that passed a minute ago is worth little, so it then says to skip ahead to a fresh key picture.
 */
class LagGuard(private val limit: Double = 3.0) {
    private var best: Double? = null
    private var last = 0.0
    private var skipping = false

    /** Whether to skip this picture. */
    fun skip(p: VideoPicture, now: Double): Boolean {
        val offset = now - p.time
        // The two clocks never run at exactly the same speed: let the best case drift slowly.
        val b = minOf((best ?: offset) + (now - last).coerceIn(0.0, 1.0) * 0.001, offset)
        best = b
        last = now
        if (offset - b > limit) skipping = true
        else if (skipping && p.key && offset - b < limit / 3) skipping = false
        return skipping
    }
}
