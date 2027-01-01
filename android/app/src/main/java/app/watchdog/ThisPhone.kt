package app.watchdog

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.os.Build
import android.os.PowerManager
import app.watchdog.core.RgbaImage
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface

/** What Android lets only a person at the phone switch on, and what the owner is told while it is off. */
val MISSING = mapOf(
    "battery" to "Android may stop WatchDog at night to save battery. Someone must tap \"Let WatchDog run all night\" on the phone.",
    "notifications" to "Notifications are off on the phone.",
    "camera" to "WatchDog may not use the phone's own camera. Someone must allow it on the phone.",
)

fun missing(c: Context, s: Settings): List<String> = buildList {
    fun has(p: String) = c.checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED
    if (!c.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(c.packageName)) add("battery")
    if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) add("notifications")
    if (s.usesPhoneCamera && !has(Manifest.permission.CAMERA)) add("camera")
}

fun maker() = Build.MANUFACTURER.replaceFirstChar { it.uppercase() }
fun phoneName() = if (Build.MODEL.startsWith(Build.MANUFACTURER, ignoreCase = true)) Build.MODEL else "${maker()} ${Build.MODEL}"

/** This phone's address on the Wi-Fi. */
fun ownAddress(): InetAddress? = try {
    NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
        .sortedByDescending { it.name.startsWith("wlan") || it.name.startsWith("eth") }
        .flatMap { it.inetAddresses.toList() }.firstOrNull { it is Inet4Address && it.isSiteLocalAddress }
} catch (_: java.io.IOException) {
    null
}

fun testPicture(c: Context): RgbaImage = c.assets.open("test-tiger.jpg").use { BitmapFactory.decodeStream(it) }.toImage()

/** Looks for the tiger in the stored photo, and measures the speed of every model on this phone. */
fun selfTest(c: Context): Pair<String, Boolean> {
    val image = testPicture(c)
    fun time(look: () -> Unit): Long {
        look()
        val start = System.nanoTime()
        repeat(3) { look() }
        return (System.nanoTime() - start) / 3_000_000
    }
    return loadDetector(c, animals = true, people = true).use { d ->
        val best = d.animals(image).filter { it.species == "tiger" }.maxOfOrNull { it.confidence } ?: 0f
        val speed = "Speed: animals ${time { d.animals(image) }} ms, people ${time { d.security!!.look(image) }} ms, careful look ${time { d.security!!.judge(image) }} ms."
        if (best >= 0.45f) "Passed. Tiger found, ${(best * 100).toInt()}% sure. $speed" to true
        else "Failed. The tiger in the test photo was not found. $speed" to false
    }
}
