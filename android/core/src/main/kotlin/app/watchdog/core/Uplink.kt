package app.watchdog.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpRetryException
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URI
import java.util.UUID

/** The owner's server. The key belongs to this phone alone and comes from [link]. */
data class ServerConfig(val url: String, val key: String) {
    fun problem(): String? = addressProblem(url) ?: if (key.isBlank()) "This phone is not linked yet." else null

    companion object {
        /** Keys and photos may travel without encryption only inside the building. */
        fun addressProblem(url: String): String? {
            val u = try { URI(url.trim()) } catch (_: Exception) { return "The server address is not valid." }
            val host = u.host ?: return "The server address must look like https://server.example.com"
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
}

/** What the owner's app shows as a code or a QR picture: https://server/link?code=12345678 */
data class LinkCode(val server: String?, val code: String) {
    companion object {
        /** Null if the text is something else, for example another QR code. */
        fun parse(text: String): LinkCode? {
            val t = text.trim()
            if ("://" !in t) return t.filter { !it.isWhitespace() && it != '-' }.takeIf { Regex("""\d{8}""").matches(it) }?.let { LinkCode(null, it) }
            val u = try { URI(t) } catch (_: Exception) { return null }
            val code = Regex("""(?:^|&)code=(\d{8})(?:&|$)""").find(u.rawQuery.orEmpty())?.groupValues?.get(1) ?: return null
            if (u.host == null || u.path != "/link") return null
            val server = "${u.scheme}://${u.host}" + if (u.port > 0) ":${u.port}" else ""
            return LinkCode(server, code).takeIf { ServerConfig.addressProblem(server) == null }
        }
    }
}

class Linked(val config: ServerConfig, val siteName: String)

/** Trades the code for this phone's own key. Throws [IOException] with a text for the person. */
fun link(server: String, code: String, device: String, version: String): Linked {
    val url = server.trim().trimEnd('/')
    ServerConfig.addressProblem(url)?.let { throw IOException(it) }
    val body = JSONObject().put("code", code).put("device_name", device.take(80)).put("app_version", version)
    val r = post("$url/v1/link", null, "application/json", body.toString().toByteArray())
    val key = r.json?.optString("key").orEmpty()
    if (r.code == 200 && key.isNotEmpty()) return Linked(ServerConfig(url, key), r.json!!.optString("site_name"))
    throw IOException(
        r.json?.optString("detail")?.takeIf { it.isNotEmpty() } ?: when (r.code) {
            0 -> "The server does not answer. Check this phone's internet."
            404 -> "This code is wrong or too old. Make a new one in the owner app."
            429 -> "Too many tries. Wait ten minutes."
            else -> "The server answered with an error (${r.code})."
        },
    )
}

/** [on] is false when the person turned the camera off on this phone. */
data class CameraReport(val id: String, val name: String, val online: Boolean, val on: Boolean = true)
data class PhoneReport(val cameras: List<CameraReport>, val battery: Int, val charging: Boolean, val temperature: Float)

private class Reply(val code: Int, val json: JSONObject?)

private fun post(url: String, key: String?, type: String, body: ByteArray): Reply = try {
    val c = URI(url).toURL().openConnection() as HttpURLConnection
    try {
        c.requestMethod = "POST"
        c.instanceFollowRedirects = false // never hand the key to another address
        c.connectTimeout = 10_000
        c.readTimeout = 40_000 // a server that is asleep takes a few seconds to wake
        c.doOutput = true
        c.setFixedLengthStreamingMode(body.size)
        if (key != null) c.setRequestProperty("Authorization", "Bearer ${key.trim()}")
        c.setRequestProperty("Content-Type", type)
        c.outputStream.use { it.write(body) }
        val code = c.responseCode
        val text = (if (code < 400) c.inputStream else c.errorStream)?.use { String(it.readUpTo(100_000)) }.orEmpty()
        Reply(code, try { JSONObject(text) } catch (_: Exception) { null })
    } finally {
        c.disconnect()
    }
} catch (e: HttpRetryException) {
    Reply(e.responseCode(), null) // how Java reports a 401
} catch (_: IOException) {
    Reply(0, null)
}

private fun InputStream.readUpTo(limit: Int): ByteArray {
    val out = ByteArrayOutputStream()
    val b = ByteArray(8192)
    while (out.size() < limit) { val n = read(b); if (n < 0) break; out.write(b, 0, n) }
    return out.toByteArray()
}

enum class SendState { NOT_SET_UP, WAITING, OK, UNREACHABLE, KEY_REFUSED, SERVER_ERROR }

/**
 * Sends alerts and health messages. They are written to [dir] first and removed only
 * when the server has them, so nothing is lost without internet. Newest goes first.
 */
class Uplink(
    private val dir: File,
    private val config: () -> ServerConfig?,
    private val version: String,
    private val maxBytes: Long = 100_000_000,
    /** Every answer brings news: the site's name and which cameras the owner turned off. */
    private val onNews: (JSONObject) -> Unit = {},
) {
    @Volatile var state = SendState.WAITING; private set
    @Volatile var lastOk = 0L; private set
    private val sendLock = Any()

    init { dir.mkdirs() }

    fun queueAlert(cameraId: String, alert: Alert, photos: List<ByteArray>, test: Boolean = false) = queue(
        JSONObject().put("kind", "detection").put("ts", alert.time).put("camera_id", cameraId).put("test", test)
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
            val uid = report.getString("uid")
            val photos = (0 until report.optInt("photos")).mapNotNull { i ->
                try { File(dir, "$uid.$i.jpg").readBytes() } catch (_: IOException) { null }
            }
            val code = send(cfg, report, photos)
            when {
                code == 200 -> remove(f)
                code == 400 || code == 413 || code == 422 -> remove(f) // it will never be accepted: do not block the others
                else -> return false
            }
        }
        true
    }

    fun heartbeat(phone: PhoneReport): Boolean = synchronized(sendLock) {
        val cfg = config()
        if (cfg == null || cfg.problem() != null) {
            state = SendState.NOT_SET_UP
            return false
        }
        val on = phone.cameras.filter { it.on }
        val body = JSONObject().put("cameras_total", on.size)
            .put("cameras_offline", JSONArray(on.filter { !it.online }.map { it.name }))
            .put("cameras", JSONArray(phone.cameras.map { JSONObject().put("id", it.id).put("name", it.name).put("online", it.online).put("on", it.on) }))
            .put("battery", phone.battery).put("charging", phone.charging).put("temp_c", phone.temperature.toDouble()).put("app_version", version)
        return post(cfg, "/v1/heartbeat", "application/json", body.toString().toByteArray()) == 200
    }

    /** One small picture, so the owner sees what each camera sees. */
    fun cameraPhoto(cameraId: String, jpeg: ByteArray): Boolean = synchronized(sendLock) {
        val cfg = config()
        cfg != null && cfg.problem() == null && post(cfg, "/v1/camera-photo?camera=$cameraId", "image/jpeg", jpeg) == 200
    }

    private fun send(cfg: ServerConfig, r: JSONObject, photos: List<ByteArray>): Int {
        r.remove("photos")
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
        val r = post(cfg.url.trim().trimEnd('/') + path, cfg.key, type, body)
        state = when (r.code) {
            200 -> { lastOk = System.currentTimeMillis(); SendState.OK }
            0 -> SendState.UNREACHABLE
            401, 403 -> SendState.KEY_REFUSED
            else -> SendState.SERVER_ERROR
        }
        if (r.code == 200) r.json?.let(onNews)
        return r.code
    }

    companion object {
        const val MAX_PHOTO = 2_000_000
        const val MAX_WAITING = 500
    }
}
