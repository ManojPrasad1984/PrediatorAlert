package app.watchdog

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import app.watchdog.core.LoginGuard
import app.watchdog.core.Rule
import app.watchdog.core.RtspUrl
import app.watchdog.core.ServerConfig
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class CameraSetup(val name: String, val url: String?) // no url = the phone's own camera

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

    var siteName: String get() = text("siteName", "My site"); set(v) = put("siteName", v)
    var animals: Boolean get() = p.getBoolean("animals", true); set(v) = put("animals", v)
    var people: Boolean get() = p.getBoolean("people", false); set(v) = put("people", v)
    var peopleFrom: Int get() = p.getInt("peopleFrom", 0); set(v) = put("peopleFrom", v)
    var peopleUntil: Int get() = p.getInt("peopleUntil", 0); set(v) = put("peopleUntil", v)
    var peopleSeconds: Int get() = p.getInt("peopleSeconds", 0); set(v) = put("peopleSeconds", v)
    var phoneCamera: Boolean get() = p.getBoolean("phoneCamera", false); set(v) = put("phoneCamera", v)
    var brand: RtspUrl.Brand
        get() = RtspUrl.Brand.entries.find { it.name == text("brand") } ?: RtspUrl.Brand.CP_PLUS
        set(v) = put("brand", v.name)
    var host: String get() = text("host"); set(v) = put("host", v)
    var user: String get() = text("user", "admin"); set(v) = put("user", v)
    var password: String get() = Vault.open(text("password")); set(v) = put("password", Vault.seal(v))
    var channels: String get() = text("channels", "1"); set(v) = put("channels", v)
    var sharp: Boolean get() = p.getBoolean("sharp", true); set(v) = put("sharp", v)
    var alarmHere: Boolean get() = p.getBoolean("alarmHere", false); set(v) = put("alarmHere", v)
    var serverUrl: String get() = text("serverUrl"); set(v) = put("serverUrl", v)
    var siteId: String get() = text("siteId"); set(v) = put("siteId", v)
    var siteKey: String get() = Vault.open(text("siteKey")); set(v) = put("siteKey", Vault.seal(v))

    fun loginGuard() = LoginGuard(p.getStringSet("refused", emptySet())!!.toMutableSet()) {
        p.edit().putStringSet("refused", it.toSet()).commit()
    }

    fun channelNumbers() = Regex("""\d+""").findAll(channels).map { it.value.toInt() }.filter { it in 1..64 }.distinct().toList()

    /** The test with ten cameras: the same cameras opened again and again, full load, and nobody is told anything. */
    var loadTest: Boolean
        get() = p.getBoolean("loadTest", false)
        set(v) { p.edit().putBoolean("loadTest", v).commit() }

    fun cameras(): List<CameraSetup> {
        val real = realCameras()
        if (!loadTest || phoneCamera || real.isEmpty()) return real.filter { !isOff(it.name) }
        return List(MAX_CAMERAS) { CameraSetup("Test ${it + 1}: ${real[it % real.size].name}", real[it % real.size].url) }
    }

    /** Every camera that is set up, also those that are turned off. */
    fun cameraNames(): List<String> =
        if (phoneCamera) listOf(PHONE) else hosts().flatMap { h -> channelNumbers().map { cameraName(h, it) } }

    private fun cameraName(host: String, n: Int) = if (hosts().size == 1) "Camera $n" else "Camera $n at $host"

    /** Cameras the person turned off, for example one that gives false alerts. */
    fun isOff(name: String) = name in p.getStringSet("off", emptySet())!!

    fun setOff(name: String, off: Boolean) {
        val now = p.getStringSet("off", emptySet())!!
        p.edit().putStringSet("off", if (off) now + name else now - name).commit()
    }

    private fun realCameras(): List<CameraSetup> =
        if (phoneCamera) listOf(CameraSetup(PHONE, null))
        else hosts().flatMap { h ->
            channelNumbers().map { n ->
                CameraSetup(cameraName(h, n), RtspUrl.recorder(brand, h, user, password, n, sharp && !loadTest && cameraNames().count { !isOff(it) } <= SHARP_CAMERAS))
            }
        }

    /** One recorder, or several IP cameras that share a password. */
    fun hosts() = host.split(',', ' ').map { it.trim() }.filter { it.isNotEmpty() }.distinct()

    fun cameraCount() = cameraNames().size

    fun server() = if (serverUrl.isBlank() || loadTest) null else ServerConfig(serverUrl, siteKey, siteId.trim(), siteName)

    fun rules() = buildList {
        if (animals) for (a in listOf("tiger", "leopard", "sloth_bear")) add(Rule(a, 0.45f))
        if (people) add(Rule("person", 0.5f, "Person", peopleFrom, peopleUntil, peopleSeconds.toDouble()))
    }

    /** What still has to be filled in before Start can work, or null. */
    fun missing(): String? = when {
        !animals && !people -> "Choose animals, people or both."
        !phoneCamera && hosts().isEmpty() -> "Enter the recorder's address."
        !phoneCamera && hosts().any { !Regex("""[\w.-]+(:\d{1,5})?""").matches(it) } -> "The recorder's address should look like 192.168.0.11"
        !phoneCamera && channelNumbers().isEmpty() -> "Enter at least one camera number."
        cameraCount() > MAX_CAMERAS -> "One phone can watch up to $MAX_CAMERAS cameras. Use a second phone for the others."
        else -> server()?.problem()
    }

    companion object {
        private const val PHONE = "Phone camera"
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
