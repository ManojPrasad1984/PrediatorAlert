package app.watchdog.core

import java.time.Instant
import java.time.ZoneId

/**
 * One thing to watch for. [from] and [until] are minutes after midnight, phone time;
 * equal values mean day and night. A range may cross midnight.
 */
data class Rule(
    val species: String,
    val threshold: Float,
    val name: String = "",
    val from: Int = 0,
    val until: Int = 0,
    val dwellSeconds: Double = 0.0,
) {
    fun armed(now: Double, zone: ZoneId): Boolean {
        if (from == until) return true
        val t = Instant.ofEpochMilli((now * 1000).toLong()).atZone(zone)
        val m = t.hour * 60 + t.minute
        return if (from < until) m in from until until else m >= from || m < until
    }
}

data class Alert(
    val camera: String,
    val species: String,
    val rule: String,
    val confidence: Float,
    val detection: Detection,
    val time: Double,
)

/**
 * Same rules as the PC version, per camera and species: sure enough, during the armed
 * hours, in [needed] of the last [window] checks, there for the rule's dwell time,
 * and then quiet for [cooldown] seconds so one leopard is one alert.
 */
class RuleWatcher(
    private val rules: List<Rule>,
    private val needed: Int = 3,
    private val window: Int = 5,
    private val cooldown: Double = 120.0,
    private val gap: Double = 10.0,
    private val zone: () -> ZoneId = ZoneId::systemDefault,
) {
    private class State {
        val history = ArrayDeque<Boolean>()
        var first: Double? = null
        var last = 0.0
        var alerted: Double? = null
        var best = 0f
    }

    private val states = HashMap<Pair<String, Int>, State>()

    fun armed(now: Double) = rules.any { it.armed(now, zone()) }

    fun update(camera: String, detections: List<Detection>, now: Double): List<Alert> {
        val alerts = mutableListOf<Alert>()
        rules.forEachIndexed { i, rule ->
            val st = states.getOrPut(camera to i) { State() }
            if (!rule.armed(now, zone())) {
                st.history.clear()
                st.first = null
                return@forEachIndexed
            }
            if (st.first != null && now - st.last > gap) st.first = null
            val best = detections.filter { it.species == rule.species && it.confidence >= rule.threshold }
                .maxByOrNull { it.confidence }
            st.history.addLast(best != null)
            if (st.history.size > window) st.history.removeFirst()
            if (best == null) return@forEachIndexed
            val first = st.first ?: now.also { st.first = it; st.best = 0f }
            st.last = now
            st.best = maxOf(st.best, best.confidence)
            if (st.history.count { it } < needed || now - first < rule.dwellSeconds) return@forEachIndexed
            if (st.alerted?.let { now - it < cooldown } == true) return@forEachIndexed
            st.alerted = now
            alerts += Alert(camera, rule.species, rule.name, st.best, best, now)
        }
        return alerts
    }
}
