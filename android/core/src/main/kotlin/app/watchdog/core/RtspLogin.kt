package app.watchdog.core

import java.io.IOException
import java.net.URI
import java.net.URLEncoder
import java.security.MessageDigest

enum class Login { OK, REFUSED, UNREACHABLE, NO_CAMERA, UNKNOWN }

/** Addresses of the common recorders. The password is escaped, so any character works. */
object RtspUrl {
    enum class Brand(val label: String) { CP_PLUS("CP PLUS / Dahua"), HIKVISION("Hikvision"), OTHER("Other") }

    fun recorder(brand: Brand, host: String, user: String, password: String, channel: Int, main: Boolean, path: String = ""): String {
        val path = when (brand) {
            Brand.CP_PLUS -> "/cam/realmonitor?channel=$channel&subtype=${if (main) 0 else 1}"
            Brand.HIKVISION -> "/Streaming/Channels/${channel}0${if (main) 1 else 2}"
            Brand.OTHER -> if (path.startsWith("/")) path else "/$path"
        }
        val address = if (Regex(""":\d+$""").containsMatchIn(host)) host else "$host:554"
        return "rtsp://${escape(user)}:${escape(password)}@$address$path"
    }

    /** The video address of any other camera, taken apart: host with port, path, and user and password if it has them. */
    class Parts(val host: String, val path: String, val user: String, val password: String)

    fun parts(address: String): Parts? {
        val m = Regex("""rtsp://(?:(.*)@)?([\w.-]+(?::\d{1,5})?)(/\S*)?""", RegexOption.IGNORE_CASE).matchEntire(address.trim()) ?: return null
        val (login, host, path) = m.destructured
        fun plain(s: String) = try { java.net.URLDecoder.decode(s.replace("+", "%2B"), "UTF-8") } catch (_: IllegalArgumentException) { s }
        return Parts(host, path.ifEmpty { "/" }, plain(login.substringBefore(':')), plain(login.substringAfter(':', "")))
    }

    private fun escape(s: String) = URLEncoder.encode(s, "UTF-8").replace("+", "%20")
}

/** What a recorder has. [brand] is the one whose addresses it understands. */
class Channels(val login: Login, val brand: RtspUrl.Brand, val numbers: List<Int>)

/**
 * Logs in once and lists the cameras. [brands]: which makes to try, most likely first. The next one
 * is tried only when the password was accepted but the address was not, so a wrong password is used once.
 */
fun listChannels(guard: LoginGuard, brands: List<RtspUrl.Brand>, host: String, user: String, password: String, known: Int, path: String = "", progress: (Int) -> Unit = {}): Channels {
    var last = Login.UNREACHABLE
    for (b in brands) {
        fun check(n: Int) = guard.check(RtspUrl.recorder(b, host, user, password, n, false, path))
        last = check(1)
        if (last == Login.UNREACHABLE || last == Login.REFUSED) return Channels(last, b, emptyList())
        if (b == RtspUrl.Brand.OTHER) return Channels(last, b, if (last == Login.OK) listOf(1) else emptyList())
        val found = mutableListOf<Int>()
        if (last == Login.OK) found += 1
        var misses = if (last == Login.OK) 0 else 1
        var n = 2
        while (n <= (if (known > 0) known else 32) && (known > 0 || misses < 2)) { // a gap of one is normal: camera 1 may be missing
            progress(n)
            when (check(n)) {
                Login.OK -> { found += n; misses = 0 }
                Login.REFUSED, Login.UNREACHABLE -> break
                else -> misses++
            }
            n++
        }
        if (found.isNotEmpty()) return Channels(Login.OK, b, found)
    }
    return Channels(last, brands.last(), emptyList())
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
    fun forget(url: String) {
        if (refused.remove(fingerprint(url))) save(refused.toSet())
    }

    /** Same recorder, user and password on another channel is the same login. */
    private fun fingerprint(url: String): String {
        val u = URI(url)
        return hex(MessageDigest.getInstance("SHA-256").digest("${u.host}:${u.port}|${u.rawUserInfo}".toByteArray()))
    }
}

class CameraException(val login: Login) : IOException(login.name)

internal fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }
