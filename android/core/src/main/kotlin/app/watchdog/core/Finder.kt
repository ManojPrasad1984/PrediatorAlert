package app.watchdog.core

import org.json.JSONObject
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** A recorder or camera on the network. [brand] is null when it did not say what it is. */
data class Found(val host: String, val brand: RtspUrl.Brand?, val name: String = "", val channels: Int = 0) {
    /** The better known of two answers from the same device. */
    fun with(o: Found) = Found(host, brand ?: o.brand, name.ifEmpty { o.name }, maxOf(channels, o.channels))
}

/**
 * Finds recorders and cameras on the network this phone is on. It asks the way the makers' own
 * search tools do (Dahua and CP PLUS, Hikvision, ONVIF) and also looks which addresses offer
 * video. It never logs in anywhere, so it cannot lock an account.
 */
object Finder {
    /** [own] is this phone's address. Blocks for a few seconds. */
    fun find(own: InetAddress, seconds: Double = 6.0, port: Int = 554): List<Found> {
        val found = ConcurrentHashMap<String, Found>()
        fun add(f: Found) { if (f.host != own.hostAddress) found.merge(f.host, f) { a, b -> a.with(b) } }
        val pool = Executors.newFixedThreadPool(64)
        try {
            val ms = (seconds * 1000).toLong()
            pool.execute { ask(own, 37810, "239.255.255.251", dahuaQuestion(), ms) { from, data -> dahuaAnswer(from, data)?.let(::add) } }
            pool.execute { ask(own, 37020, "239.255.255.250", hikvisionQuestion(), ms) { from, data -> hikvisionAnswer(from, data)?.let(::add) } }
            pool.execute { ask(own, 3702, "239.255.255.250", onvifQuestion(), ms) { from, data -> onvifAnswer(from, data)?.let(::add) } }
            for (host in neighbours(own)) pool.execute { if (offersVideo(host, port)) add(Found(host, null)) }
            pool.shutdown()
            pool.awaitTermination(ms + 4000, TimeUnit.MILLISECONDS)
        } finally {
            pool.shutdownNow()
        }
        return found.values.sortedWith(compareByDescending<Found> { it.channels }.thenBy { it.brand == null }.thenBy { it.host })
    }

    /** The 254 addresses that share the first three numbers. Home and shop routers use exactly these. */
    fun neighbours(own: InetAddress): List<String> {
        val a = own.address
        if (a.size != 4) return emptyList()
        val start = a.take(3).joinToString(".") { (it.toInt() and 255).toString() }
        return (1..254).map { "$start.$it" }.filter { it != own.hostAddress }
    }

    private fun offersVideo(host: String, port: Int): Boolean {
        repeat(2) { // a sleeping Wi-Fi camera can miss the first knock
            try {
                Socket().use { s ->
                    s.connect(InetSocketAddress(host, port), 900)
                    s.soTimeout = 2000
                    s.getOutputStream().write("OPTIONS rtsp://$host:$port/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: WatchDog\r\n\r\n".toByteArray())
                    val b = ByteArray(5)
                    var n = 0
                    while (n < 5) { val got = s.getInputStream().read(b, n, 5 - n); if (got < 0) break; n += got }
                    return String(b, 0, n) == "RTSP/"
                }
            } catch (_: java.net.ConnectException) {
                return false // somebody is there, but without video
            } catch (_: IOException) {
            }
        }
        return false
    }

    private fun ask(own: InetAddress, port: Int, group: String, question: ByteArray, ms: Long, onAnswer: (String, ByteArray) -> Unit) {
        try {
            DatagramSocket(InetSocketAddress(own, 0)).use { s ->
                s.broadcast = true
                val end = System.nanoTime() + ms * 1_000_000
                val targets = listOf(group, "255.255.255.255", neighbours(own).firstOrNull()?.substringBeforeLast('.')?.plus(".255")).filterNotNull()
                val buffer = ByteArray(65_536)
                var sent = 0
                while (System.nanoTime() < end) {
                    if (sent < 3) { // such messages get lost easily on Wi-Fi
                        sent++
                        for (t in targets) try { s.send(DatagramPacket(question, question.size, InetAddress.getByName(t), port)) } catch (_: IOException) { }
                    }
                    s.soTimeout = if (sent < 3) 700 else 500
                    val p = DatagramPacket(buffer, buffer.size)
                    try {
                        s.receive(p)
                        onAnswer(p.address.hostAddress!!, buffer.copyOf(p.length))
                    } catch (_: java.net.SocketTimeoutException) {
                    }
                }
            }
        } catch (_: IOException) { // this way of asking does not work here; the others go on
        }
    }

    // ---- Dahua, also sold as CP PLUS: JSON after a header of 32 bytes ------------------

    fun dahuaQuestion(): ByteArray {
        val json = """{"method":"DHDiscover.search","params":{"mac":"","uni":1}}""".toByteArray()
        return ByteBuffer.allocate(32 + json.size).order(ByteOrder.LITTLE_ENDIAN)
            .putInt(0x20).put("DHIP".toByteArray()).putInt(0).putInt(0).putInt(json.size).putInt(0).putInt(json.size).putInt(0)
            .put(json).array()
    }

    fun dahuaAnswer(from: String, data: ByteArray): Found? = try {
        val text = String(data, Charsets.UTF_8)
        val info = JSONObject(text.substring(text.indexOf('{'), text.lastIndexOf('}') + 1)).getJSONObject("params").getJSONObject("deviceInfo")
        val channels = info.optInt("VideoInputChannels") + info.optInt("RemoteVideoInputChannels")
        Found(from, RtspUrl.Brand.CP_PLUS, plain(info.optString("DeviceType").ifEmpty { info.optString("MachineName") }), channels.coerceIn(0, 64))
    } catch (_: Exception) {
        null
    }

    // ---- Hikvision -------------------------------------------------------------------

    fun hikvisionQuestion() =
        """<?xml version="1.0" encoding="utf-8"?><Probe><Uuid>${UUID.randomUUID().toString().uppercase()}</Uuid><Types>inquiry</Types></Probe>""".toByteArray()

    fun hikvisionAnswer(from: String, data: ByteArray): Found? {
        val text = String(data, Charsets.UTF_8)
        if ("<ProbeMatch>" !in text) return null
        fun value(tag: String) = Regex("<$tag>([^<]*)</$tag>").find(text)?.groupValues?.get(1).orEmpty()
        val channels = (value("AnalogChannelNum").toIntOrNull() ?: 0) + (value("DigitalChannelNum").toIntOrNull() ?: 0)
        return Found(from, RtspUrl.Brand.HIKVISION, plain(value("DeviceDescription")), channels.coerceIn(0, 64))
    }

    // ---- ONVIF, which most cameras understand --------------------------------------------

    fun onvifQuestion() = (
        """<?xml version="1.0" encoding="UTF-8"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" """ +
            """xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" """ +
            """xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><e:Header><w:MessageID>uuid:${UUID.randomUUID()}</w:MessageID>""" +
            """<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To><w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>""" +
            """</e:Header><e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>"""
        ).toByteArray()

    fun onvifAnswer(from: String, data: ByteArray): Found? {
        val text = String(data, Charsets.UTF_8)
        if ("ProbeMatches" !in text || "onvif" !in text) return null
        fun scope(name: String) = Regex("onvif://www\\.onvif\\.org/$name/([^\\s<]+)").find(text)?.groupValues?.get(1)
            ?.let { try { java.net.URLDecoder.decode(it, "UTF-8") } catch (_: Exception) { it } }.orEmpty()
        val name = plain(listOf(scope("name"), scope("hardware")).filter { it.isNotEmpty() }.distinct().joinToString(" "))
        val brand = when {
            Regex("hikvision|hiwatch", RegexOption.IGNORE_CASE).containsMatchIn(name) -> RtspUrl.Brand.HIKVISION
            Regex("dahua|cp.?plus", RegexOption.IGNORE_CASE).containsMatchIn(name) -> RtspUrl.Brand.CP_PLUS
            else -> null
        }
        return Found(from, brand, name)
    }

    /** Text from the network is shown on the screen: keep it short and harmless. */
    private fun plain(s: String) = s.filter { it.isLetterOrDigit() || it in " -_./()" }.trim().take(40)
}
