package app.watchdog

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager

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

/** Turns changes in the phone's condition into messages, one per incident. */
class PhoneWatch(private val send: (String) -> Unit) {
    private val told = HashSet<String>()

    fun check(s: PhoneStatus) {
        report("power", !s.plugged, s.plugged, "The phone has no power from its charger. Battery ${s.percent}%. Please check the charger.", "The phone is charging again.")
        report("low", !s.plugged && s.percent <= 20, s.plugged, "The phone's battery is at ${s.percent}%. WatchDog stops when it is empty.", null)
        report("hot", s.temperature >= 46, s.temperature < 42, "The phone is hot (${s.temperature.toInt()} °C). Please move it to a cooler place with moving air.", null)
    }

    private fun report(key: String, bad: Boolean, over: Boolean, text: String, end: String?) {
        if (bad) { if (told.add(key)) send(text) } else if (over && told.remove(key) && end != null) send(end)
    }
}
