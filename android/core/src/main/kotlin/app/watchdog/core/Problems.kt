package app.watchdog.core

import org.json.JSONObject

enum class Level { WARN, BAD }

data class Problem(val key: String, val level: Level, val text: String, val since: Double) {
    fun json(): JSONObject = JSONObject().put("key", key).put("level", level.name.lowercase()).put("text", text).put("since", since)
}

data class PhoneFacts(
    val percent: Int, val plugged: Boolean, val temperature: Float, val wifiDbm: Int?, val onMobileData: Boolean, val freeMb: Long,
)

/**
 * What the owner must know about, each with its own patience: a problem counts once it has lasted
 * long enough, and ends only when things are clearly better, so a value at the limit does not flicker.
 */
class Problems {
    private class State(var from: Double, var problem: Problem? = null)
    private val states = LinkedHashMap<String, State>()
    private val seen = HashSet<String>()

    val now: List<Problem> get() = states.values.mapNotNull { it.problem }

    /** [level] null: not a problem now. [over]: clearly better; in between, a known problem stays. */
    fun set(time: Double, key: String, level: Level?, text: String, patience: Double = 0.0, over: Boolean = level == null) {
        seen += key
        val st = states[key]
        if (level == null) {
            if (over || st?.problem == null) states.remove(key)
            return
        }
        val s = st ?: State(time).also { states[key] = it }
        if (time < s.from) s.from = time // the clock was set back
        if (s.problem != null || time - s.from >= patience) s.problem = Problem(key, level, text, s.problem?.since ?: s.from)
    }

    /** Ends problems of cameras or recorders that no longer exist. Call after every round. */
    fun endRound() {
        states.keys.retainAll(seen)
        seen.clear()
    }

    fun phone(time: Double, f: PhoneFacts) {
        set(time, "power", if (f.plugged) null else Level.BAD, "The charger is unplugged or has no power. Battery ${f.percent}%.", 60.0)
        set(time, "battery", if (!f.plugged && f.percent <= 30) Level.BAD else null, "The battery is down to ${f.percent}%. WatchDog stops when it is empty.", over = f.plugged)
        set(time, "battery_last", if (!f.plugged && f.percent <= 10) Level.BAD else null, "Only ${f.percent}% battery left. WatchDog stops soon.", over = f.plugged)
        val t = f.temperature
        set(time, "heat", if (t >= 48) Level.BAD else if (t >= 44) Level.WARN else null, "The phone is hot, ${t.toInt()} °C. Move it out of the sun, to a place with moving air.", over = t < 42)
        set(time, "wifi", if (f.wifiDbm != null && f.wifiDbm < -75) Level.WARN else null, "The phone's Wi-Fi is weak (${f.wifiDbm} dBm). Move it closer to the router.", 300.0, f.wifiDbm == null || f.wifiDbm > -70)
        set(time, "network", if (f.onMobileData) Level.WARN else null, "The phone uses mobile data instead of the Wi-Fi.", 300.0)
        set(time, "storage", if (f.freeMb < 150) Level.BAD else if (f.freeMb < 500) Level.WARN else null, "Only ${f.freeMb} MB of storage is free on the phone.", over = f.freeMb > 600)
    }
}
