package app.watchdog.core

import org.json.JSONArray
import org.json.JSONObject
import java.net.InetAddress
import java.security.GeneralSecurityException
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.spec.MGF1ParameterSpec
import java.security.spec.PKCS8EncodedKeySpec
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.OAEPParameterSpec
import javax.crypto.spec.PSource

/** [brand] null: the phone finds out. [login] is readable only by this phone; null: it keeps the one it has. */
data class RecorderSetting(val id: String, val brand: RtspUrl.Brand?, val login: String?)

/** [recorder] empty: the phone's own camera. [start] and [end]: minutes of the day, equal = day and night. */
data class CameraSetting(
    val id: String, val recorder: String, val channel: Int, val name: String, val on: Boolean = true,
    val animals: Boolean = true, val people: Boolean = false, val start: Int = 0, val end: Int = 0, val seconds: Int = 0,
    val zones: List<Zone> = emptyList(),
) {
    /** Where a zone watches for people, only the zone tells about them. */
    val peopleAnywhere get() = people && zones.none { it.watch != Watch.PARKED }

    fun rules() = buildList {
        if (animals) for (a in listOf("tiger", "leopard", "sloth_bear")) add(Rule(a, 0.45f, "", start, end))
        if (peopleAnywhere) add(Rule("person", 0.3f, "Person", start, end, seconds.toDouble()))
    }

    fun json(): JSONObject = JSONObject().put("id", id).put("recorder", recorder).put("channel", channel).put("name", name).put("on", on)
        .put("animals", animals).put("people", people).put("start", start).put("end", end).put("seconds", seconds)
        .apply { if (zones.isNotEmpty()) put("zones", JSONArray(zones.map(::json))) }

    private fun json(z: Zone) = JSONObject().put("id", z.id).put("name", z.name).put("watch", z.watch.name.lowercase())
        .put("points", JSONArray(z.points.map { JSONArray(listOf(it.x.toDouble(), it.y.toDouble())) }))
        .put("start", z.from).put("end", z.until).put("seconds", z.seconds.toInt())

    companion object {
        const val MAX_ZONES = 8

        private fun zone(o: JSONObject): Zone {
            val points = o.optJSONArray("points")?.let { a ->
                List(a.length()) { i -> a.getJSONArray(i).let { Point(it.getDouble(0).toFloat(), it.getDouble(1).toFloat()) } }
            }.orEmpty()
            require(points.isEmpty() || points.size in 3..12) { "A zone needs 3 to 12 corners" }
            require(points.all { it.x in 0f..1f && it.y in 0f..1f }) { "A zone lies outside the picture" }
            val watch = requireNotNull(Watch.entries.find { it.name.equals(o.optString("watch"), ignoreCase = true) }) { "This version does not know this kind of zone" }
            val (start, end) = listOf("start", "end").map { k -> o.optInt(k).also { require(it in 0 until 1440) { "A time is not valid" } } }
            return Zone(
                id(o.getString("id")), o.optString("name").trim().take(60).ifEmpty { "the zone" }, watch, points, start, end, o.optInt("seconds", 30).coerceIn(5, 3600).toDouble(),
            )
        }

        fun read(o: JSONObject): CameraSetting {
            fun minute(key: String) = o.optInt(key).also { require(it in 0 until 1440) { "A time is not valid" } }
            return CameraSetting(
                id(o.getString("id")), o.optString("recorder").let { if (it.isEmpty()) it else id(it) },
                o.optInt("channel").also { require(it in 0..64) { "A camera number is not valid" } },
                o.getString("name").trim().take(60).ifEmpty { "Camera" }, o.optBoolean("on", true),
                o.optBoolean("animals", true), o.optBoolean("people"), minute("start"), minute("end"), o.optInt("seconds").coerceIn(0, 600),
                o.optJSONArray("zones").objects().map(::zone).also { require(it.size <= MAX_ZONES) { "A camera can have up to $MAX_ZONES zones" } },
            )
        }
    }
}

/** Everything the owner sets in the owner's app. The phone only carries it out. */
data class SiteSettings(
    val rev: Int, val watching: Boolean, val sharp: Boolean, val alarmHere: Boolean, val lock: Boolean,
    val recorders: List<RecorderSetting>, val cameras: List<CameraSetting>,
) {
    companion object {
        const val MAX_CAMERAS = 10

        /** Throws [IllegalArgumentException] or a JSON error with the reason: then the old settings stay. */
        fun read(o: JSONObject): SiteSettings {
            val recorders = o.optJSONArray("recorders").objects().map { r ->
                RecorderSetting(id(r.getString("id")), RtspUrl.Brand.entries.find { it.name == r.optString("brand") }, if (r.isNull("login")) null else r.optString("login").ifEmpty { null })
            }
            val cameras = o.optJSONArray("cameras").objects().map(CameraSetting::read)
            require(cameras.size <= MAX_CAMERAS) { "One phone can watch up to $MAX_CAMERAS cameras" }
            require(cameras.map { it.id }.toSet().size == cameras.size && recorders.map { it.id }.toSet().size == recorders.size) { "An id is used twice" }
            val known = recorders.map { it.id }.toSet()
            require(cameras.all { it.recorder.isEmpty() || it.recorder in known }) { "A camera belongs to an unknown recorder" }
            return SiteSettings(
                o.getInt("rev"), o.optBoolean("watching", true), o.optBoolean("sharp", true), o.optBoolean("alarm_here"), o.optBoolean("lock", true), recorders, cameras,
            )
        }
    }
}

private fun id(s: String) = s.also { require(Regex("[A-Za-z0-9_-]{1,40}").matches(it)) { "An id is not valid" } }

fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList() else List(length()) { getJSONObject(it) }

/** One thing the owner asked for, such as a test. Each is done once. */
data class Command(val id: String, val type: String, val recorder: String) {
    companion object {
        fun readAll(a: JSONArray?): List<Command> = a.objects().take(20).map { Command(id(it.getString("id")), it.getString("type"), it.optString("recorder")) }
    }
}

data class RecorderLogin(val host: String, val user: String, val password: String, val path: String)

/** This phone's own key pair. The owner's browser locks a recorder login with the public half; only this phone can open it. */
class PhoneKey(val publicKey: String, private val privateKey: String) {
    /** Throws [IllegalArgumentException] with the reason, for the owner. */
    fun open(login: String): RecorderLogin {
        val o = try {
            val key = KeyFactory.getInstance("RSA").generatePrivate(PKCS8EncodedKeySpec(Base64.getDecoder().decode(privateKey)))
            val c = Cipher.getInstance("RSA/ECB/OAEPPadding")
            c.init(Cipher.DECRYPT_MODE, key, OAEPParameterSpec("SHA-256", "MGF1", MGF1ParameterSpec.SHA256, PSource.PSpecified.DEFAULT))
            JSONObject(String(c.doFinal(Base64.getDecoder().decode(login)), Charsets.UTF_8))
        } catch (e: GeneralSecurityException) {
            throw IllegalArgumentException("The recorder login was made for another phone. Please type it again.")
        } catch (e: org.json.JSONException) {
            throw IllegalArgumentException("The recorder login can not be read. Please type it again.")
        }
        val host = o.optString("host")
        require(isLocal(host)) { "The recorder's address must be one on the site's own network, like 192.168.0.11" }
        val path = o.optString("path")
        require(path.isEmpty() || Regex("/\\S*").matches(path)) { "The video address is not valid" }
        return RecorderLogin(host, o.optString("user", "admin"), o.optString("password"), path)
    }

    /** The recorder's password goes to devices in the building and nowhere else, whoever asks. */
    private fun isLocal(host: String): Boolean {
        val m = Regex("""(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?""").matchEntire(host) ?: return false
        val a = try { InetAddress.getByName(m.groupValues[1]) } catch (_: Exception) { return false }
        return a.isSiteLocalAddress
    }

    fun store() = "$publicKey|$privateKey"

    companion object {
        fun create(): PhoneKey {
            val pair = KeyPairGenerator.getInstance("RSA").apply { initialize(2048) }.generateKeyPair()
            val e = Base64.getEncoder()
            return PhoneKey(e.encodeToString(pair.public.encoded), e.encodeToString(pair.private.encoded))
        }

        fun restore(s: String) = s.split('|').takeIf { it.size == 2 }?.let { PhoneKey(it[0], it[1]) }
    }
}

/**
 * When to report. Slow reports go out on the clock, so that all phones wake the sleeping server together.
 * A change worth telling goes at once.
 */
class Beat {
    private var period = -1L
    private var sent = 0.0
    private var told = ""

    fun due(now: Double, every: Int, news: String): Boolean =
        news != told || if (every < 60) now - sent >= every || now < sent else (now / every).toLong() != period

    fun done(now: Double, every: Int, news: String) {
        sent = now
        period = (now / every).toLong()
        told = news
    }
}
