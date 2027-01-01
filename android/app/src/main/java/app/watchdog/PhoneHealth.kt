package app.watchdog

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import app.watchdog.core.PhoneFacts

data class PhoneStatus(val percent: Int, val plugged: Boolean, val temperature: Float, val throttled: Int)

fun phoneStatus(context: Context): PhoneStatus {
    val i = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
    val level = i?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
    val scale = i?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
    val thermal = if (Build.VERSION.SDK_INT >= 29) context.getSystemService(PowerManager::class.java).currentThermalStatus else 0
    return PhoneStatus(
        percent = if (level < 0) 100 else level * 100 / maxOf(1, scale),
        plugged = (i?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 1) ?: 1) != 0,
        temperature = (i?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0) / 10f,
        throttled = thermal,
    )
}

/** Pictures per second per camera: fewer when hot, because a phone that shuts down sees nothing. */
fun picturesPerSecond(s: PhoneStatus) = when {
    s.temperature >= 48 || s.throttled >= 3 -> 1.0
    s.temperature >= 44 || s.throttled >= 2 -> 2.0
    else -> 3.0
}


/** What the owner is told about the phone itself. */
fun phoneFacts(context: Context, s: PhoneStatus = phoneStatus(context)): PhoneFacts {
    val network = context.getSystemService(ConnectivityManager::class.java)
    val kind = network.activeNetwork?.let(network::getNetworkCapabilities)
    val wifi = context.applicationContext.getSystemService(WifiManager::class.java)
    @Suppress("DEPRECATION") // the replacement needs a callback and gives the same number
    val dbm = wifi.connectionInfo?.rssi?.takeIf { it in -126..-1 && kind?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true }
    return PhoneFacts(
        s.percent, s.plugged, s.temperature, dbm, kind?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true,
        storage(context).filesDir.usableSpace / 1_000_000,
    )
}
