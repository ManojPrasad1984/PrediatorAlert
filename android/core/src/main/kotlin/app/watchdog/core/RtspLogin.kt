package app.watchdog.core

import java.io.IOException
import java.net.URI
import java.net.URLEncoder
import java.security.MessageDigest

enum class Login { OK, REFUSED, UNREACHABLE, NO_CAMERA, UNKNOWN }

/** Addresses of the common recorders. The password is escaped, so any character works. */
object RtspUrl {
    enum class Brand(val label: String) { CP_PLUS("CP PLUS / Dahua"), HIKVISION("Hikvision") }

    fun recorder(brand: Brand, host: String, user: String, password: String, channel: Int, main: Boolean): String {
        val path = when (brand) {
            Brand.CP_PLUS -> "/cam/realmonitor?channel=$channel&subtype=${if (main) 0 else 1}"
            Brand.HIKVISION -> "/Streaming/Channels/${channel}0${if (main) 1 else 2}"
        }
        val address = if (Regex(""":\d+$""").containsMatchIn(host)) host else "$host:554"
        return "rtsp://${escape(user)}:${escape(password)}@$address$path"
    }

    private fun escape(s: String) = URLEncoder.encode(s, "UTF-8").replace("+", "%20")
}

/**
 * Recorders lock the account after a few wrong passwords. So logins to a recorder happen one
 * after the other, and once a password is refused it is never used again until it is changed.
 */
class LoginGuard(private val refused: MutableSet<String>, private val save: (Set<String>) -> Unit = {}) {
    /** Opens the camera, or throws [CameraException]. */
    @Synchronized
    fun open(url: String): RtspClient {
        val key = fingerprint(url)
        if (key in refused) throw CameraException(Login.REFUSED)
        return try {
            RtspClient.open(url)
        } catch (e: CameraException) {
            if (e.login == Login.REFUSED) {
                refused += key
                save(refused.toSet())
            }
            throw e
        }
    }

    fun check(url: String): Login = try {
        open(url).close()
        Login.OK
    } catch (e: CameraException) {
        e.login
    }

    /** Only after the person asks for another try, for example after an account was unlocked. */
    @Synchronized
    fun forget() {
        refused.clear()
        save(emptySet())
    }

    /** Same recorder, user and password on another channel is the same login. */
    private fun fingerprint(url: String): String {
        val u = URI(url)
        return hex(MessageDigest.getInstance("SHA-256").digest("${u.host}:${u.port}|${u.rawUserInfo}".toByteArray()))
    }
}

class CameraException(val login: Login) : IOException(login.name)

internal fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
