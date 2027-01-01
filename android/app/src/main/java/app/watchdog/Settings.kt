package app.watchdog

import android.content.Context
import android.os.UserManager
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import app.watchdog.core.CameraSetting
import app.watchdog.core.Linked
import app.watchdog.core.LoginGuard
import app.watchdog.core.PhoneKey
import app.watchdog.core.RecorderLogin
import app.watchdog.core.RtspUrl
import app.watchdog.core.ServerConfig
import app.watchdog.core.SiteSettings
import app.watchdog.core.objects
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import java.security.MessageDigest
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Storage that can be read before the phone is unlocked, so that watching goes on by itself after
 * a power cut although a screen lock is set. The secrets in it are encrypted once more, see [Vault].
 */
fun storage(context: Context): Context {
    val app = context.applicationContext
    val early = app.createDeviceProtectedStorageContext()
    if (!moved && app.getSystemService(UserManager::class.java).isUserUnlocked) synchronized(Vault) {
        if (!moved) { // version 0.2 kept everything in the other place
            if (File(app.dataDir, "shared_prefs/settings.xml").exists()) early.moveSharedPreferencesFrom(app, "settings")
            for (d in listOf("alerts", "outbox")) {
                val to = File(early.filesDir, d).apply { mkdirs() }
                File(app.filesDir, d).listFiles().orEmpty().forEach { f ->
                    if (!File(to, f.name).exists()) f.copyTo(File(to, f.name))
                    f.delete()
                }
            }
            moved = true
        }
    }
    return early
}

@Volatile private var moved = false

/** A recorder, or one IP camera. [brand] null: not known yet. [login] marks which login of the owner this is. */
data class Recorder(
    val id: String, val brand: RtspUrl.Brand?, val host: String, val user: String, val path: String, val login: String,
    /** What the last look at it gave: a word of the site phone API, and its camera numbers. */
    val state: String = "", val channels: List<Int> = emptyList(),
)

data class CameraSetup(val id: String, val name: String, val url: String?, val setting: CameraSetting)

/** Everything the detector needs to know. Watching starts afresh when this changes. */
data class Plan(val cameras: List<CameraSetup>, val alarmHere: Boolean, val loadTest: Boolean)

/**
 * What this phone was told by the owner's app. Nobody can change it on the phone.
 * Secrets are encrypted with a key that never leaves the phone.
 */
class Settings(private val app: Context) {
    private val p = storage(app).getSharedPreferences("settings", Context.MODE_PRIVATE)

    private fun text(key: String, default: String = "") = p.getString(key, default) ?: default
    private fun put(key: String, value: String) = p.edit().putString(key, value).apply()

    /** The owner wants this site watched. Written at once: a restart depends on it. */
    var on: Boolean
        get() = p.getBoolean("on", false)
        private set(v) { p.edit().putBoolean("on", v).commit() }

    /** When we last told the server about a crash. Written at once: the app is about to end. */
    var crashTold: Double
        get() = text("crashTold", "0").toDoubleOrNull() ?: 0.0
        set(v) { p.edit().putString("crashTold", v.toString()).commit() }

    /** The app was running at this time. */
    var alive: Long get() = p.getLong("alive", 0); set(v) = p.edit().putLong("alive", v).apply()

    var siteName: String get() = text("siteName", "This site"); set(v) = put("siteName", v)
    val serverUrl get() = text("serverUrl")
    val linked get() = text("siteKey").isNotEmpty()
    val rev get() = p.getInt("rev", 0)
    val lock get() = p.getBoolean("lock", true)
    /** Why the newest settings could not be used, for the owner. */
    var error: String get() = text("error"); set(v) = put("error", v)
    var nextSeconds: Int get() = p.getInt("nextSeconds", 600); set(v) = p.edit().putInt("nextSeconds", v).apply()
    var wake: String get() = text("wake"); set(v) = put("wake", v)
    /** The person who set up the phone went through the maker's battery settings. */
    var makerDone: Boolean get() = p.getBoolean("makerDone", false); set(v) = p.edit().putBoolean("makerDone", v).apply()
    /** Why the link ended, until there is a new one. */
    var ended: String get() = text("ended"); set(v) = put("ended", v)

    val phoneKey: PhoneKey
        get() = synchronized(Vault) {
            PhoneKey.restore(Vault.open(text("phoneKey"))) ?: PhoneKey.create().also { p.edit().putString("phoneKey", Vault.seal(it.store())).commit() }
        }

    /** After a restart some phones may not open our secrets before the first unlock. Then nothing may be tried with empty ones. */
    fun shut() = linked && !app.getSystemService(UserManager::class.java).isUserUnlocked && Vault.open(text("siteKey")).isEmpty()

    fun server() = if (!linked) null else ServerConfig(serverUrl, Vault.open(text("siteKey")))

    /** Whose phone this is. Empty after an update from version 0.2, until the server says it. */
    var account: String get() = text("account"); set(v) = put("account", v)

    /** A phone that changes to another owner starts empty, so nobody can take over a site with an account of their own. */
    fun link(l: Linked) {
        val before = account
        if (before.isNotEmpty() && before != l.account) wipe()
        p.edit().putString("serverUrl", l.config.url).putString("siteKey", Vault.seal(l.config.key)).putString("account", l.account)
            .putInt("rev", 0).putInt("nextSeconds", 5).remove("ended").remove("results").remove("error").apply()
        if (l.siteName.isNotEmpty()) siteName = l.siteName
        forgetPhotos()
    }

    /** The owner took this phone away from the site. */
    fun wipe() {
        val keep = listOf("phoneKey", "makerDone").associateWith { p.all[it] }
        p.edit().clear().apply {
            (keep["phoneKey"] as? String)?.let { putString("phoneKey", it) }
            (keep["makerDone"] as? Boolean)?.let { putBoolean("makerDone", it) }
        }.commit()
        for (d in listOf("alerts", "outbox")) File(storage(app).filesDir, d).listFiles()?.forEach { it.delete() }
    }

    fun photoSent(id: String) = text("photo-$id", "0").toLongOrNull() ?: 0L
    fun photoSent(id: String, at: Long) = put("photo-$id", at.toString())
    fun forgetPhotos() = p.edit().apply { p.all.keys.filter { it.startsWith("photo-") }.forEach(::remove) }.apply()

    fun loginGuard() = LoginGuard(p.getStringSet("refused", emptySet())!!.toMutableSet()) {
        p.edit().putStringSet("refused", it.toSet()).commit()
    }

    /** The test with ten cameras runs until this time. Nobody is told anything about animals meanwhile. */
    var loadTestUntil: Long get() = p.getLong("loadTestUntil", 0); set(v) { p.edit().putLong("loadTestUntil", v).commit() }
    val loadTest get() = System.currentTimeMillis().let { it < loadTestUntil && loadTestUntil - it < 3600_000 }

    /** Answers to what the owner asked for, by the id of the question. Kept until the server has them. */
    var results: Map<String, JSONObject>
        get() = JSONArray(text("results", "[]")).objects().associateBy { it.getString("id") }
        set(v) { p.edit().putString("results", JSONArray(v.values.toList()).toString()).commit() }

    var found: JSONArray get() = JSONArray(text("found", "[]")); set(v) = put("found", v.toString())

    var recorders: List<Recorder>
        get() = JSONArray(text("recorders", "[]")).objects().map { r ->
            Recorder(
                r.getString("id"), RtspUrl.Brand.entries.find { it.name == r.optString("brand") }, r.optString("host"), r.optString("user"), r.optString("path"), r.optString("login"),
                r.optString("state"), r.optJSONArray("channels").let { a -> List(a?.length() ?: 0) { a!!.getInt(it) } },
            )
        }
        private set(v) {
            p.edit().putString(
                "recorders",
                JSONArray(v.map {
                    JSONObject().put("id", it.id).put("brand", it.brand?.name ?: "").put("host", it.host).put("user", it.user).put("path", it.path)
                        .put("login", it.login).put("state", it.state).put("channels", JSONArray(it.channels))
                }).toString(),
            ).commit()
        }

    @Synchronized fun change(id: String, how: (Recorder) -> Recorder) { recorders = recorders.map { if (it.id == id) how(it) else it } }

    /** Every camera that is set up, also those that are turned off. */
    var cameras: List<CameraSetting>
        get() = JSONArray(text("cameras", "[]")).objects().map { o ->
            if (o.has("on")) CameraSetting.read(o)
            else CameraSetting( // from version 0.2, where one choice was for all cameras
                o.getString("id"), o.optString("recorder"), o.getInt("channel"), o.getString("name"), !o.optBoolean("off"),
                p.getBoolean("animals", true), p.getBoolean("people", false), p.getInt("peopleFrom", 0), p.getInt("peopleUntil", 0), p.getInt("peopleSeconds", 0),
            )
        }
        private set(v) { p.edit().putString("cameras", JSONArray(v.map { it.json() }).toString()).commit() }

    /**
     * Takes over the owner's settings, all or nothing. Returns what it could not do, for the owner.
     */
    @Synchronized fun apply(s: SiteSettings): String {
        val old = recorders.associateBy { it.id }
        val logins = HashMap<String, RecorderLogin>()
        var problem = ""
        val fresh = s.recorders.map { r ->
            val have = old[r.id]
            val tag = r.login?.let(::fingerprint)
            if (tag == null || tag == have?.login) {
                return@map (have ?: Recorder(r.id, r.brand, "", "", "", "", "no_login")).let { if (r.brand != null && r.brand != it.brand) it.copy(brand = r.brand, state = if (it.host.isEmpty()) "no_login" else "") else it }
            }
            try {
                val l = phoneKey.open(r.login!!).let { l -> if (l.password.isEmpty() && have?.host == l.host) l.copy(password = password(r.id)) else l }
                logins[r.id] = l
                Recorder(r.id, if (l.path.isNotEmpty()) RtspUrl.Brand.OTHER else r.brand, l.host, l.user, l.path, tag)
            } catch (e: IllegalArgumentException) {
                problem = e.message.orEmpty()
                have ?: Recorder(r.id, r.brand, "", "", "", tag, "no_login")
            }
        }
        p.edit().apply {
            for ((id, l) in logins) putString("password-$id", Vault.seal(l.password))
            for (id in old.keys - fresh.map { it.id }.toSet()) remove("password-$id")
            putBoolean("sharp", s.sharp).putBoolean("alarmHere", s.alarmHere).putBoolean("lock", s.lock).putInt("rev", s.rev)
        }.commit()
        recorders = fresh
        cameras = s.cameras
        on = s.watching
        error = problem
        return problem
    }

    private fun fingerprint(s: String) = Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(s.toByteArray()), Base64.NO_WRAP)

    fun password(recorder: String) = Vault.open(text("password-$recorder"))

    fun url(r: Recorder, channel: Int, sharp: Boolean = false) =
        RtspUrl.recorder(r.brand ?: RtspUrl.Brand.CP_PLUS, r.host, r.user, password(r.id), channel, sharp, r.path)

    /** What this phone reads: the cameras that are on, or ten of them for the test. */
    fun plan(): Plan {
        val all = cameras
        val test = loadTest
        val by = recorders.filter { it.host.isNotEmpty() }.associateBy { it.id }
        val sharp = p.getBoolean("sharp", true) && !test && all.count { it.on } <= SHARP_CAMERAS
        val ready = all.filter { it.recorder.isEmpty() || it.recorder in by }
        val real = ready.filter { it.recorder.isNotEmpty() }
        val list = if (test && real.isNotEmpty()) List(SiteSettings.MAX_CAMERAS) { i ->
            real[i % real.size].let { CameraSetup("test${i + 1}", "Test ${i + 1}: ${it.name}", url(by.getValue(it.recorder), it.channel), it.copy(animals = true)) }
        } else if (!on) emptyList()
        else ready.filter { it.on && (it.animals || it.people) }.map { c -> CameraSetup(c.id, c.name, by[c.recorder]?.let { url(it, c.channel, sharp) }, c) }
        return Plan(list, p.getBoolean("alarmHere", false) && !test, test)
    }

    val usesPhoneCamera get() = on && !loadTest && cameras.any { it.recorder.isEmpty() && it.on }

    /** Something to do for the service: an owner to report to, or cameras from version 0.2 to go on watching. */
    val busy get() = linked || on && cameras.isNotEmpty()

    companion object {
        /** With more cameras than this the recorder's light stream is used, or the phone cannot keep up. */
        const val SHARP_CAMERAS = 2
    }
}

private object Vault {
    private const val ALIAS = "settings"

    private fun old() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.getKey(ALIAS, null) as? SecretKey

    private fun key(): SecretKey = old() ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
        init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build(),
        )
    }.generateKey()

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
            c.init(Cipher.DECRYPT_MODE, old()!!, GCMParameterSpec(128, b, 0, 12))
            String(c.doFinal(b, 12, b.size - 12))
        } catch (_: Exception) {
            "" // the phone's key is gone: the person has to type it again
        }
    }
}
