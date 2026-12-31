package app.watchdog.core

import java.io.IOException
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.Base64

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
 * Recorders lock the account after a few wrong passwords. So: ask once before every
 * connection, and once a password is refused never use it again until it is changed.
 */
class LoginGuard(private val refused: MutableSet<String>, private val save: (Set<String>) -> Unit = {}) {
    @Synchronized
    fun check(url: String): Login {
        val key = fingerprint(url)
        if (key in refused) return Login.REFUSED
        val answer = RtspLogin.check(url)
        if (answer == Login.REFUSED) {
            refused += key
            save(refused.toSet())
        }
        return answer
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

internal fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }

object RtspLogin {
    /** One DESCRIBE, answered with the password at most once. */
    fun check(url: String, timeoutMs: Int = 5000): Login {
        val u = try { URI(url) } catch (_: Exception) { return Login.UNKNOWN }
        if (!u.scheme.equals("rtsp", true) || u.host == null) return Login.UNKNOWN
        val port = if (u.port > 0) u.port else 554
        val plain = "rtsp://${u.host}:$port${u.rawPath}" + (u.rawQuery?.let { "?$it" } ?: "")
        return try {
            Socket().use { s ->
                s.connect(InetSocketAddress(u.host, port), timeoutMs)
                s.soTimeout = timeoutMs
                val (code, head) = ask(s, plain, 1, null)
                if (code == 401 && u.rawUserInfo != null) {
                    val user = decode(u.rawUserInfo.substringBefore(':'))
                    val password = decode(u.rawUserInfo.substringAfter(':', ""))
                    answer(ask(s, plain, 2, authorization(head, user, password, plain)).first)
                } else {
                    answer(code)
                }
            }
        } catch (_: IOException) {
            Login.UNREACHABLE
        }
    }

    private fun answer(code: Int) = when (code) {
        200 -> Login.OK
        401, 403 -> Login.REFUSED
        404 -> Login.NO_CAMERA
        else -> Login.UNKNOWN
    }

    private fun decode(s: String) = URLDecoder.decode(s.replace("+", "%2B"), "UTF-8")

    private fun ask(s: Socket, url: String, seq: Int, auth: String?): Pair<Int, String> {
        val request = "DESCRIBE $url RTSP/1.0\r\nCSeq: $seq\r\nAccept: application/sdp\r\n" +
            (auth?.let { "Authorization: $it\r\n" } ?: "") + "\r\n"
        s.getOutputStream().run { write(request.toByteArray()); flush() }
        val head = readHead(s.getInputStream())
        return (head.split(' ').getOrNull(1)?.toIntOrNull() ?: 0) to head
    }

    private fun readHead(input: InputStream): String {
        val out = StringBuilder()
        while (!out.endsWith("\r\n\r\n") && out.length < 16_384) {
            val c = input.read()
            if (c < 0) break
            out.append(c.toChar())
        }
        // Skip a body, so the next answer on this connection starts at its first line.
        val length = Regex("""(?im)^Content-Length:\s*(\d+)""").find(out)?.groupValues?.get(1)?.toLongOrNull() ?: 0
        for (i in 0 until minOf(length, 65_536)) if (input.read() < 0) break
        return out.toString()
    }

    internal fun authorization(head: String, user: String, password: String, url: String): String {
        val digest = Regex("""(?im)^WWW-Authenticate:\s*Digest\s+(.*)$""").find(head)
            ?: return "Basic " + Base64.getEncoder().encodeToString("$user:$password".toByteArray())
        val f = Regex("""(\w+)="([^"]*)"""").findAll(digest.groupValues[1]).associate { it.groupValues[1] to it.groupValues[2] }
        val realm = f["realm"].orEmpty()
        val nonce = f["nonce"].orEmpty()
        val response = md5("${md5("$user:$realm:$password")}:$nonce:${md5("DESCRIBE:$url")}")
        return "Digest username=\"$user\", realm=\"$realm\", nonce=\"$nonce\", uri=\"$url\", response=\"$response\""
    }

    private fun md5(s: String) = hex(MessageDigest.getInstance("MD5").digest(s.toByteArray()))
}
