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

/** Looks for the tiger in the stored photo and measures the speed. */
fun selfTest(c: Context): Pair<String, Boolean> {
    val image = testPicture(c)
    return loadDetector(c, animals = true, people = false).use { d ->
        d.detect(image)
        val start = System.nanoTime()
        var found = d.detect(image)
        repeat(4) { found = d.detect(image) }
        val ms = (System.nanoTime() - start) / 5_000_000
        val best = found.filter { it.species == "tiger" }.maxOfOrNull { it.confidence } ?: 0f
        if (best >= 0.45f) "Passed. Tiger found, ${(best * 100).toInt()}% sure, $ms ms per check." to true
        else "Failed. The tiger in the test photo was not found ($ms ms per check)." to false
    }
}
