package app.watchdog.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpRetryException
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URI
import java.util.Base64
import java.util.UUID

/**
 * Where alerts go. With a [siteId] it talks to the hub on Azure (predatoralert.hub),
 * without one to the WatchDog alert server (central), which calls and messages people.
 */
data class ServerConfig(val url: String, val key: String, val siteId: String, val siteName: String) {
    val isHub get() = siteId.isNotBlank()

    /** Keys and photos may travel without encryption only inside the building. */
    fun problem(): String? {
        val u = try { URI(url.trim()) } catch (_: Exception) { return "The server address is not valid." }
        val host = u.host ?: return "The server address must look like https://server.example.com"
        if (key.isBlank()) return "The site key is missing."
        if (u.scheme == "https") return null
        if (u.scheme == "http" && isPrivate(host)) return null
        return "The server address must start with https://"
    }

    private fun isPrivate(host: String): Boolean {
        if (host == "localhost") return true
        if (!Regex("""\d{1,3}(\.\d{1,3}){3}""").matches(host)) return false
        val a = try { InetAddress.getByName(host) } catch (_: Exception) { return false }
        return a.isSiteLocalAddress || a.isLoopbackAddress
    }
}

enum class SendState { NOT_SET_UP, WAITING, OK, UNREACHABLE, KEY_REFUSED, SERVER_ERROR }

/**
 * Sends alerts and health messages. They are written to [dir] first and removed only
 * when the server has them, so nothing is lost without internet. Newest goes first.
 */
class Uplink(private val dir: File, private val config: () -> ServerConfig?, private val version: String, private val maxBytes: Long = 100_000_000) {
    @Volatile var state = SendState.WAITING; private set
    @Volatile var lastOk = 0L; private set
    private val sendLock = Any()

    init { dir.mkdirs() }

    fun queueAlert(id: Long, alert: Alert, photos: List<ByteArray>) = queue(
        JSONObject().put("kind", "detection").put("event_id", id).put("ts", alert.time)
            .put("camera", alert.camera.take(80)).put("species", alert.species).put("rule", alert.rule.take(100))
            .put("confidence", alert.confidence.toDouble().coerceIn(0.0, 1.0)),
        photos.filter { it.size <= MAX_PHOTO }.take(3),
    )

    fun queueHealth(text: String, now: Double) =
        queue(JSONObject().put("kind", "health").put("ts", now).put("text", text.take(500)), emptyList())

    private fun queue(report: JSONObject, photos: List<ByteArray>) {
        val uid = UUID.randomUUID().toString().replace("-", "") // lets the server recognise a repeat
        report.put("uid", uid).put("photos", photos.size)
        photos.forEachIndexed { i, p -> File(dir, "$uid.$i.jpg").writeBytes(p) }
        // The report appears last and in one step, so a crash never leaves half of one.
        val tmp = File(dir, "$uid.tmp")
        tmp.writeText(report.toString())
        val name = "%013d-%s.json".format(System.currentTimeMillis(), uid)
        if (!tmp.renameTo(File(dir, name))) throw IOException("Could not save the report")
        trim()
    }

    private fun waiting() = dir.listFiles { f -> f.name.endsWith(".json") }.orEmpty().sortedByDescending { it.name }

    fun waitingCount() = waiting().size

    /** Weeks without internet must not fill a small phone: the oldest go first. */
    private fun trim() {
        var bytes = dir.listFiles().orEmpty().sumOf { it.length() }
        waiting().reversed().forEach { f ->
            val left = waiting().size
            if (left <= 1 || (left <= MAX_WAITING && bytes <= maxBytes)) return
            bytes -= remove(f)
        }
    }

    /** Returns the bytes freed. */
    private fun remove(f: File): Long {
        val uid = f.name.substringAfter('-').removeSuffix(".json")
        val all = listOf(f) + (0 until 3).map { File(dir, "$uid.$it.jpg") }
        return all.sumOf { it.length().also { _ -> it.delete() } }
    }

    /** Sends everything waiting. False if it should be tried again later. */
    fun drain(): Boolean = synchronized(sendLock) {
        val cfg = config()
        if (cfg == null || cfg.problem() != null) {
            state = SendState.NOT_SET_UP
            return true
        }
        while (true) {
            val f = waiting().firstOrNull() ?: break // asks again each time: a newer one goes first
            val report = try { JSONObject(f.readText()) } catch (_: Exception) { remove(f); continue }
            if (cfg.isHub && report.getString("kind") == "health") { remove(f); continue } // the hub shows heartbeats only
            val uid = report.getString("uid")
            val photos = (0 until report.optInt("photos")).mapNotNull { i ->
                try { File(dir, "$uid.$i.jpg").readBytes() } catch (_: IOException) { null }
            }
            val code = if (cfg.isHub) sendToHub(cfg, report, photos) else sendToCentral(cfg, report, photos)
            when {
                code == 200 -> remove(f)
                code == 400 || code == 413 || code == 422 -> remove(f) // it will never be accepted: do not block the others
                else -> return false
            }
        }
        true
    }

    /** [cameras]: name to online. */
    fun heartbeat(cameras: Map<String, Boolean>, now: Double): Boolean = synchronized(sendLock) {
        val cfg = config()
        if (cfg == null || cfg.problem() != null) {
            state = SendState.NOT_SET_UP
            return false
        }
        val code = if (cfg.isHub) {
            val body = JSONObject().put("type", "heartbeat").put("site_id", cfg.siteId).put("ts", now)
                .put("site_name", cfg.siteName).put("sent_by", "watchdog-android/$version")
                .put("cameras", JSONObject(cameras))
            post(cfg, "/api/ingest", "application/json", body.toString().toByteArray())
        } else {
            val body = JSONObject().put("cameras_total", cameras.size)
                .put("cameras_offline", JSONArray(cameras.filterValues { !it }.keys.toList()))
            post(cfg, "/v1/heartbeat", "application/json", body.toString().toByteArray())
        }
        return code == 200
    }

    private fun sendToHub(cfg: ServerConfig, r: JSONObject, photos: List<ByteArray>): Int {
        val body = JSONObject().put("type", "event").put("site_id", cfg.siteId).put("sent_by", "watchdog-android/$version")
        for (k in listOf("event_id", "ts", "camera", "species", "confidence")) body.put(k, r.get(k))
        photos.firstOrNull()?.let { body.put("snapshot_jpeg_b64", Base64.getEncoder().encodeToString(it)) }
        return post(cfg, "/api/ingest", "application/json", body.toString().toByteArray())
    }

    private fun sendToCentral(cfg: ServerConfig, r: JSONObject, photos: List<ByteArray>): Int {
        r.remove("photos")
        r.remove("event_id")
        r.put("sent_at", System.currentTimeMillis() / 1000.0)
        val boundary = "watchdog" + UUID.randomUUID().toString().replace("-", "")
        val out = ByteArrayOutputStream()
        fun text(s: String) = out.write(s.toByteArray())
        text("--$boundary\r\nContent-Disposition: form-data; name=\"report\"\r\n\r\n$r\r\n")
        for (p in photos) {
            text("--$boundary\r\nContent-Disposition: form-data; name=\"photos\"; filename=\"photo.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n")
            out.write(p)
            text("\r\n")
        }
        text("--$boundary--\r\n")
        return post(cfg, "/v1/reports", "multipart/form-data; boundary=$boundary", out.toByteArray())
    }

    private fun post(cfg: ServerConfig, path: String, type: String, body: ByteArray): Int {
        val code = try {
            val c = URI(cfg.url.trim().trimEnd('/') + path).toURL().openConnection() as HttpURLConnection
            try {
                c.requestMethod = "POST"
                c.instanceFollowRedirects = false // never hand the key to another address
                c.connectTimeout = 10_000
                c.readTimeout = 40_000 // a hub that is asleep takes a few seconds to wake
                c.doOutput = true
                c.setFixedLengthStreamingMode(body.size)
                c.setRequestProperty("Authorization", "Bearer ${cfg.key.trim()}")
                c.setRequestProperty("Content-Type", type)
                c.outputStream.use { it.write(body) }
                c.responseCode
            } finally {
                c.disconnect()
            }
        } catch (e: HttpRetryException) {
            e.responseCode() // how Java reports a 401
        } catch (_: IOException) {
            0
        }
        state = when (code) {
            200 -> { lastOk = System.currentTimeMillis(); SendState.OK }
            0 -> SendState.UNREACHABLE
            401, 403 -> SendState.KEY_REFUSED
            else -> SendState.SERVER_ERROR
        }
        return code
    }

    companion object {
        const val MAX_PHOTO = 2_000_000
        const val MAX_WAITING = 500
    }
}
