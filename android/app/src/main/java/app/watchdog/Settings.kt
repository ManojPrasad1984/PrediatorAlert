package app.watchdog

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import app.watchdog.core.LoginGuard
import app.watchdog.core.Rule
import app.watchdog.core.RtspUrl
import app.watchdog.core.ServerConfig
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** A recorder, or one IP camera. [path] is only for makes we do not know. */
data class Recorder(val id: String, val brand: RtspUrl.Brand, val host: String, val user: String, val path: String = "")

/** [id] stays the same for ever: the owner's app knows the camera by it. No [recorder] = the phone's own camera. */
data class Camera(val id: String, val name: String, val recorder: String?, val channel: Int, val off: Boolean = false)

data class CameraSetup(val id: String, val name: String, val url: String?)

/** Everything the person sets up. The two secrets are encrypted with a key that never leaves the phone. */
class Settings(context: Context) {
    private val p = context.applicationContext.getSharedPreferences("settings", Context.MODE_PRIVATE)

    private fun text(key: String, default: String = "") = p.getString(key, default) ?: default
    private fun put(key: String, value: Any) = p.edit().apply {
        when (value) {
            is Boolean -> putBoolean(key, value)
            is Int -> putInt(key, value)
            else -> putString(key, value.toString())
        }
    }.apply()

    /** The person pressed Start and has not pressed Stop. Written at once: a restart depends on it. */
    var on: Boolean
        get() = p.getBoolean("on", false)
        set(v) { p.edit().putBoolean("on", v).commit() }

    /** When we last told the server about a crash. Written at once: the app is about to end. */
    var crashTold: Double
        get() = text("crashTold", "0").toDoubleOrNull() ?: 0.0
        set(v) { p.edit().putString("crashTold", v.toString()).commit() }

    var siteName: String get() = text("siteName", "This site"); set(v) = put("siteName", v)
    var animals: Boolean get() = p.getBoolean("animals", true); set(v) = put("animals", v)
    var people: Boolean get() = p.getBoolean("people", false); set(v) = put("people", v)
    var peopleFrom: Int get() = p.getInt("peopleFrom", 0); set(v) = put("peopleFrom", v)
    var peopleUntil: Int get() = p.getInt("peopleUntil", 0); set(v) = put("peopleUntil", v)
    var peopleSeconds: Int get() = p.getInt("peopleSeconds", 0); set(v) = put("peopleSeconds", v)
    var sharp: Boolean get() = p.getBoolean("sharp", true); set(v) = put("sharp", v)
    var alarmHere: Boolean get() = p.getBoolean("alarmHere", false); set(v) = put("alarmHere", v)
    var serverUrl: String get() = text("serverUrl"); set(v) = put("serverUrl", v)
    var siteKey: String get() = Vault.open(text("siteKey")); set(v) = put("siteKey", Vault.seal(v))
    val linked get() = text("siteKey").isNotEmpty()
    /** Cameras the owner turned off in the owner's app. They are still watched; the server keeps quiet about them. */
    var muted: Set<String> get() = p.getStringSet("muted", emptySet())!!; set(v) = p.edit().putStringSet("muted", v).apply()
    var heartbeatSeconds: Int get() = p.getInt("heartbeatSeconds", 3600); set(v) = put("heartbeatSeconds", v)
    /** The guided setup was finished once. */
    var ready: Boolean get() = p.getBoolean("ready", false); set(v) = put("ready", v)

    /** Every answer from the server brings these. */
    fun news(o: JSONObject) {
        o.optString("site_name").takeIf { it.isNotEmpty() && it != siteName }?.let { siteName = it }
        if (o.has("heartbeat_seconds")) o.optInt("heartbeat_seconds").coerceIn(60, 86_400).let { if (it != heartbeatSeconds) heartbeatSeconds = it }
        o.optJSONArray("muted")?.let { a -> List(a.length()) { a.optString(it) }.toSet().let { if (it != muted) muted = it } }
    }

    fun unlink() = p.edit().remove("siteKey").remove("serverUrl").remove("muted").apply()

    fun photoSent(id: String) = text("photo-$id", "0").toLongOrNull() ?: 0L
    fun photoSent(id: String, at: Long) = put("photo-$id", at)
    fun forgetPhotos() = p.edit().apply { p.all.keys.filter { it.startsWith("photo-") }.forEach(::remove) }.apply()

    fun loginGuard() = LoginGuard(p.getStringSet("refused", emptySet())!!.toMutableSet()) {
        p.edit().putStringSet("refused", it.toSet()).commit()
    }

    /** The test with ten cameras: the same cameras opened again and again, full load, and nobody is told anything. */
    var loadTest: Boolean
        get() = p.getBoolean("loadTest", false)
        set(v) { p.edit().putBoolean("loadTest", v).commit() }

    var recorders: List<Recorder>
        get() = list("recorders") { Recorder(it.getString("id"), RtspUrl.Brand.valueOf(it.getString("brand")), it.getString("host"), it.getString("user"), it.optString("path")) }
        private set(v) = put("recorders", JSONArray(v.map { JSONObject().put("id", it.id).put("brand", it.brand.name).put("host", it.host).put("user", it.user).put("path", it.path) }))

    /** Every camera that is set up, also those that are turned off. */
    var cameras: List<Camera>
        get() = list("cameras") { Camera(it.getString("id"), it.getString("name"), it.optString("recorder").ifEmpty { null }, it.getInt("channel"), it.optBoolean("off")) }
        private set(v) = put("cameras", JSONArray(v.map { JSONObject().put("id", it.id).put("name", it.name).put("recorder", it.recorder ?: "").put("channel", it.channel).put("off", it.off) }))

    private fun <T> list(key: String, read: (JSONObject) -> T): List<T> = JSONArray(text(key, "[]")).let { a -> List(a.length()) { read(a.getJSONObject(it)) } }

    private fun newId() = UUID.randomUUID().toString().take(8)

    /** Adds cameras, or gives the ones we already know from this recorder a new login. */
    fun add(r: Recorder, password: String, channels: List<Int>) {
        val known = recorders.find { it.host == r.host && it.path == r.path }
        val rec = if (known == null) r.copy(id = newId()) else r.copy(id = known.id)
        recorders = recorders.filter { it.id != rec.id } + rec
        put("password-${rec.id}", Vault.seal(password))
        val have = cameras.filter { it.recorder == rec.id }.map { it.channel }
        cameras = cameras.toMutableList().apply {
            for (n in channels - have.toSet()) add(Camera(newId(), freeName(if (r.brand == RtspUrl.Brand.OTHER) "Camera" else "Camera $n", this), rec.id, n))
        }
    }

    /** The router gave the recorder a new address. */
    fun move(old: Recorder, host: String) {
        if (host != old.host && recorders.none { it.host == host && it.path == old.path }) recorders = recorders.map { if (it.id == old.id) it.copy(host = host) else it }
    }

    fun addPhoneCamera() { if (cameras.none { it.recorder == null }) cameras = cameras + Camera(newId(), freeName("Phone camera", cameras), null, 0) }

    fun freeName(want: String, others: List<Camera>): String {
        val used = others.map { it.name }
        return generateSequence(1) { it + 1 }.map { if (it == 1) want else "$want ($it)" }.first { it !in used }
    }

    fun change(c: Camera) { cameras = cameras.map { if (it.id == c.id) c else it } }

    fun remove(id: String) {
        cameras = cameras.filter { it.id != id }
        val used = cameras.map { it.recorder }.toSet()
        recorders.filter { it.id !in used }.forEach { p.edit().remove("password-${it.id}").apply() }
        recorders = recorders.filter { it.id in used }
    }

    fun password(r: Recorder) = Vault.open(text("password-${r.id}"))

    /** What this phone reads: the cameras that are on, or ten of them for the test. */
    fun watched(): List<CameraSetup> {
        val all = cameras
        val sharpNow = sharp && !loadTest && all.count { !it.off } <= SHARP_CAMERAS
        val by = recorders.associateBy { it.id }
        fun url(c: Camera) = by[c.recorder]?.let { RtspUrl.recorder(it.brand, it.host, it.user, password(it), c.channel, sharpNow, it.path) }
        if (loadTest) all.filter { it.recorder != null }.takeIf { it.isNotEmpty() }?.let { real ->
            return List(MAX_CAMERAS) { i -> real[i % real.size].let { CameraSetup("test${i + 1}", "Test ${i + 1}: ${it.name}", url(it)) } }
        }
        return all.filter { !it.off }.map { CameraSetup(it.id, it.name, url(it)) }
    }

    val usesPhoneCamera get() = !loadTest && cameras.any { it.recorder == null && !it.off }

    fun server() = if (!linked || loadTest) null else ServerConfig(serverUrl, siteKey)

    fun rules() = buildList {
        if (animals) for (a in listOf("tiger", "leopard", "sloth_bear")) add(Rule(a, 0.45f))
        if (people) add(Rule("person", 0.5f, "Person", peopleFrom, peopleUntil, peopleSeconds.toDouble()))
    }

    /** What still has to be done before Start can work, or null. */
    fun missing(): String? = when {
        cameras.isEmpty() -> "Add a camera first."
        !animals && !people -> "Choose animals, people or both."
        else -> null
    }

    companion object {
        const val MAX_CAMERAS = 10
        /** With more cameras than this the recorder's light stream is used, or the phone cannot keep up. */
        const val SHARP_CAMERAS = 2
    }
}

private object Vault {
    private const val ALIAS = "settings"

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build(),
            )
        }.generateKey()
    }

    fun seal(s: String): String {
        if (s.isEmpty()) return ""
        val c = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        return Base64.encodeToString(c.iv + c.doFinal(s.toByteArray()), Base64.NO_WRAP)
    }

    fun open(s: String): String {
        if (s.isEmpty()) return ""
        return try {
            val b = Base64.decode(s, Base64.NO_WRAP)
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b, 0, 12))
            String(c.doFinal(b, 12, b.size - 12))
        } catch (_: Exception) {
            "" // the phone's key is gone: the person has to type it again
        }
    }
}
