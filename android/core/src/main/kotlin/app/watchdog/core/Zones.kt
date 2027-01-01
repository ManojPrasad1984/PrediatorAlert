package app.watchdog.core

import java.time.ZoneId
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

/** A corner of a zone, as a share of the picture: 0,0 is top left and 1,1 bottom right. */
data class Point(val x: Float, val y: Float)

enum class Watch {
    /** Someone steps into the zone: a yard, the top of a wall, a closed shop. */
    ENTER,

    /** Someone stays at it: a door, a diesel tank, the tyres. */
    STAY,

    /** A vehicle that stands in the zone moves or is gone. */
    PARKED,
}

/**
 * One thing the owner wants to be warned of. No [points] means the whole picture.
 * [from] and [until] are minutes after midnight; equal values mean day and night.
 */
data class Zone(
    val id: String,
    val name: String,
    val watch: Watch,
    val points: List<Point> = emptyList(),
    val from: Int = 0,
    val until: Int = 0,
    val seconds: Double = 30.0, // only for STAY
) {
    init { require(points.isEmpty() || points.size >= 3) { "A zone needs at least 3 corners" } }

    private val hours = Rule("", 0f, from = from, until = until)
    fun armed(now: Double, zone: ZoneId) = hours.armed(now, zone)

    fun contains(x: Float, y: Float): Boolean {
        if (points.isEmpty()) return true
        var inside = false
        var j = points.size - 1
        for (i in points.indices) {
            val a = points[i]
            val b = points[j]
            if ((a.y > y) != (b.y > y) && x < (b.x - a.x) * (y - a.y) / (b.y - a.y) + a.x) inside = !inside
            j = i
        }
        return inside
    }

    /** Shares of the box and of the zone that lie in each other, from a grid of points. */
    fun overlap(b: Box): Pair<Float, Float> {
        var boxHits = 0
        for (i in 0 until GRID) for (k in 0 until GRID) {
            if (contains(b.x1 + (b.x2 - b.x1) * (i + .5f) / GRID, b.y1 + (b.y2 - b.y1) * (k + .5f) / GRID)) boxHits++
        }
        if (points.isEmpty()) return 1f to (b.x2 - b.x1) * (b.y2 - b.y1)
        val zx = points.minOf { it.x }; val zw = points.maxOf { it.x } - zx
        val zy = points.minOf { it.y }; val zh = points.maxOf { it.y } - zy
        var zoneAll = 0
        var zoneHits = 0
        for (i in 0 until GRID) for (k in 0 until GRID) {
            val x = zx + zw * (i + .5f) / GRID
            val y = zy + zh * (k + .5f) / GRID
            if (!contains(x, y)) continue
            zoneAll++
            if (x in b.x1..b.x2 && y in b.y1..b.y2) zoneHits++
        }
        return boxHits.toFloat() / (GRID * GRID) to if (zoneAll == 0) 0f else zoneHits.toFloat() / zoneAll
    }

    private companion object { const val GRID = 12 }
}

/** A box as shares of the picture. */
data class Box(val x1: Float, val y1: Float, val x2: Float, val y2: Float) {
    val height get() = y2 - y1
    val width get() = x2 - x1
    val cx get() = (x1 + x2) / 2
    val cy get() = (y1 + y2) / 2

    fun iou(o: Box): Float {
        val w = min(x2, o.x2) - max(x1, o.x1)
        val h = min(y2, o.y2) - max(y1, o.y1)
        if (w <= 0 || h <= 0) return 0f
        return w * h / (width * height + o.width * o.height - w * h)
    }
}

data class ZoneAlert(
    val zone: Zone,
    /** For the owner, such as "2 people have been at the diesel tank for 2 minutes". */
    val text: String,
    val detection: Detection,
    val time: Double,
    /**
     * More worrying than usual: several people, somebody who does not leave, or a vehicle that moves
     * right after somebody was at it. Never used to hold an alert back, only to press harder.
     */
    val urgent: Boolean = false,
)

/** Perhaps a person in a zone, too unsure for an alert. Worth a question to a bigger model, where the owner allows it. */
data class Doubt(val zone: Zone, val detection: Detection, val time: Double)

/**
 * The theft rules of one camera. Call [update] after every look of the detector, also when it
 * found nothing. It says what was seen, never that somebody is a thief.
 */
class ZoneWatcher(
    private val zones: List<Zone>,
    /** From here a sighting counts; two at [sure] or three at this are believed. */
    private val threshold: Float = 0.3f,
    private val sure: Float = 0.5f,
    private val cooldown: Double = 120.0,
    private val remind: Double = 900.0,
    private val zoneId: () -> ZoneId = ZoneId::systemDefault,
) {
    /** One person, followed from check to check. */
    private class Track(var box: Box, var time: Double) {
        val visits = HashMap<String, Visit>()
        /** Seen standing about. Somebody hurrying past is soon forgotten, or the next one would take over their time. */
        var still = false
        val patience get() = if (still) GAP else 4.0
    }

    /** One person in one zone. */
    private inner class Visit(val since: Double) {
        var last = since
        val seen = ArrayDeque<Float>()
        var alerted: Double? = null
        val believed get() = seen.size >= 3 || seen.count { it >= sure } >= 2
    }

    /** A vehicle standing still. */
    private class Parked(var box: Box, val since: Double, var detection: Detection) {
        var looks = 1
        var last = since
        var patch: FloatArray? = null
        var missing: Double? = null
        var missed = 0
        var visited = -1e9 // when somebody was last beside it
        val settled get() = looks >= 4 && last - since >= SETTLE
    }

    private val tracks = mutableListOf<Track>()
    private val parked = HashMap<String, MutableList<Parked>>()
    private val left = mutableListOf<Pair<Box, Double>>() // vehicles that were reported
    private val quietUntil = HashMap<String, Double>()
    private val urgentAt = HashMap<String, Double>()

    /** From the last [update]. Nothing is lost when nobody looks at them. */
    var doubts: List<Doubt> = emptyList(); private set
    private class Hint(var box: Box) { val times = ArrayDeque<Double>() }
    private val hints = HashMap<String, MutableList<Hint>>()
    private val asked = mutableListOf<Triple<String, Box, Double>>()

    /**
     * Seen faintly three times within 12 seconds at about the same place, with no clear person in the zone.
     * At most one question per zone in 5 minutes, and a bush that looks like a person is asked about once in 6 hours.
     */
    private fun doubt(z: Zone, faint: List<Pair<Detection, Box>>, clearPerson: Boolean, now: Double): Doubt? {
        val list = hints.getOrPut(z.id) { mutableListOf() }
        for (h in list) while (h.times.isNotEmpty() && now - h.times.first() > GAP) h.times.removeFirst()
        list.removeAll { it.times.isEmpty() }
        asked.removeAll { now - it.third > 6 * 3600 }
        if (clearPerson) return null
        var out: Doubt? = null
        for ((d, b) in faint) {
            if (!inZone(z, b)) continue
            val h = list.firstOrNull { abs(it.box.cx - b.cx) < b.height && abs(it.box.cy - b.cy) < b.height } ?: Hint(b).also { list += it }
            h.box = b
            h.times.addLast(now)
            if (out != null || h.times.size < 3) continue
            if (asked.any { (id, place, t) -> id == z.id && (now - t < 300 || place.iou(b) > 0.5f) }) continue
            asked += Triple(z.id, b, now)
            out = Doubt(z, d, now)
        }
        return out
    }

    fun armed(now: Double) = zones.any { it.armed(now, zoneId()) }

    /** What to ask of the detector; nothing when no zone is armed. */
    fun wanted(now: Double): Set<String> = buildSet {
        for (z in zones) if (z.armed(now, zoneId())) add(if (z.watch == Watch.PARKED) VEHICLE else PERSON)
    }

    /**
     * [width] and [height] are those of the picture the boxes refer to; [grey] is its [smallGrey].
     * [clear] is false while the camera is covered or turned: then nothing is said about vehicles.
     */
    fun update(found: List<Detection>, width: Int, height: Int, grey: FloatArray, now: Double, clear: Boolean = true): List<ZoneAlert> {
        val alerts = mutableListOf<ZoneAlert>()
        fun box(d: Detection) = Box(d.x1 / width, d.y1 / height, d.x2 / width, d.y2 / height)
        val people = found.filter { it.species == PERSON && it.confidence >= threshold }.map { it to box(it) }
        val vehicles = found.filter { it.species == VEHICLE && it.confidence >= VEHICLE_SURE }.map { it to box(it) }

        val faint = found.filter { it.species == PERSON && it.confidence < threshold }.map { it to box(it) }
        val open = mutableListOf<Doubt>()
        val matched = follow(people.map { it.second }, now)
        for (z in zones) {
            if (!z.armed(now, zoneId())) {
                tracks.forEach { it.visits.remove(z.id) }
                parked.remove(z.id)
                continue
            }
            if (z.watch == Watch.PARKED) {
                if (clear) vehicleGone(z, vehicles, people.map { it.second }, grey, now)?.let { alerts += it }
                continue
            }
            val inside = people.indices.filter { inZone(z, people[it].second) }
            if (clear) doubt(z, faint, inside.isNotEmpty() || now < (quietUntil[z.id] ?: 0.0), now)?.let { open += it }
            for (i in inside) see(z, matched[i], people[i].first, now)
            for (i in inside) judge(z, matched[i], people[i].first, inside.map { matched[it] }, now)?.let { alerts += it }
        }
        doubts = open
        return alerts
    }

    /** Feet within half a vehicle of it: a person in front of or next to it, not one far behind. */
    private fun beside(person: Box, vehicle: Box) =
        person.cx > vehicle.x1 - vehicle.width / 2 && person.cx < vehicle.x2 + vehicle.width / 2 &&
            person.y2 > vehicle.cy && person.y2 < vehicle.y2 + vehicle.height / 2

    private fun inZone(z: Zone, b: Box): Boolean {
        // Entering is about where the feet are, so someone walking past in front of a yard is not in it.
        if (z.contains(b.cx, b.y2 - b.height * 0.03f)) return true
        if (z.watch == Watch.ENTER) return false
        // A door or a tank stands upright: the body covers it while the feet are beside it.
        val (ofBox, ofZone) = z.overlap(b)
        return ofBox >= 0.25f || ofZone >= 0.5f
    }

    private fun see(z: Zone, t: Track, d: Detection, now: Double) {
        var v = t.visits[z.id]
        if (v == null || now - v.last > GAP) v = Visit(now).also { new -> new.alerted = v?.alerted; t.visits[z.id] = new }
        v.last = now
        v.seen.addLast(d.confidence)
        if (v.seen.size > 5) v.seen.removeFirst()
    }

    private fun judge(z: Zone, t: Track, d: Detection, inside: List<Track>, now: Double): ZoneAlert? {
        val v = t.visits.getValue(z.id)
        val stayed = now - v.since
        if (!v.believed || z.watch == Watch.STAY && stayed < z.seconds) return null
        // Passers-by do not count: with STAY only those who stayed as well.
        val count = inside.map { it.visits.getValue(z.id) }
            .count { it.believed && (z.watch != Watch.STAY || now - it.since >= z.seconds / 2) }
        val long = stayed >= if (z.watch == Watch.STAY) max(120.0, z.seconds * 3) else 180.0
        val urgent = count >= 2 || long
        val rises = urgent && now - (urgentAt[z.id] ?: -1e9) >= remind
        if (!rises) {
            if (v.alerted?.let { now - it < remind } == true) return null
            // Somebody else shortly after the first is the same event.
            if (v.alerted == null && now < (quietUntil[z.id] ?: 0.0)) return null
        }
        if (urgent) urgentAt[z.id] = now
        v.alerted = now
        quietUntil[z.id] = now + cooldown
        val who = if (count >= 2) "$count people" else "Someone"
        val text = when {
            z.watch == Watch.STAY -> "$who ${if (count >= 2) "have" else "has"} been at ${z.name} for ${span(stayed)}"
            long -> "$who ${if (count >= 2) "are" else "is"} still in ${z.name}, after ${span(stayed)}"
            else -> "$who ${if (count >= 2) "are" else "is"} in ${z.name}"
        }
        return ZoneAlert(z, text, d, now, urgent)
    }

    /** Gives each person the track of the nearest earlier one. Checks can be seconds apart, so boxes need not touch. */
    private fun follow(boxes: List<Box>, now: Double): List<Track> {
        tracks.removeAll { now - it.time > it.patience }
        val pairs = buildList {
            boxes.forEachIndexed { i, b ->
                for (t in tracks) {
                    val size = max(b.height, t.box.height)
                    val dt = now - t.time
                    val reach = size * if (dt <= 2) 0.5 + 0.8 * dt else 1.0
                    // x and y are shares of different lengths; 16:9 is close enough here.
                    val far = hypot((b.cx - t.box.cx) * 16 / 9.0, (b.cy - t.box.cy).toDouble())
                    if (far <= reach && min(b.height, t.box.height) > size * 0.4) add(Triple(far / reach, i, t))
                }
            }
        }.sortedBy { it.first }
        val out = arrayOfNulls<Track>(boxes.size)
        val used = HashSet<Track>()
        for ((_, i, t) in pairs) if (out[i] == null && used.add(t)) out[i] = t
        return boxes.mapIndexed { i, b ->
            val t = out[i] ?: return@mapIndexed Track(b, now).also { tracks += it }
            val moved = hypot((b.cx - t.box.cx) * 16 / 9.0, (b.cy - t.box.cy).toDouble()) / max(b.height, t.box.height)
            t.still = moved < 0.5 * max(0.5, now - t.time)
            t.box = b
            t.time = now
            t
        }
    }

    private fun vehicleGone(z: Zone, seen: List<Pair<Detection, Box>>, people: List<Box>, grey: FloatArray, now: Double): ZoneAlert? {
        val list = parked.getOrPut(z.id) { mutableListOf() }
        val free = seen.filter { (_, b) -> z.overlap(b).let { (ofBox, ofZone) -> ofBox >= 0.5f || ofZone >= 0.6f } }.toMutableList()
        var alert: ZoneAlert? = null
        val gone = mutableListOf<Parked>()
        for (p in list) {
            if (people.any { beside(it, p.box) }) p.visited = now
            val here = free.maxByOrNull { it.second.iou(p.box) }?.takeIf { it.second.iou(p.box) >= 0.6f }
            if (here != null) {
                free.remove(here)
                p.looks++
                p.last = now
                p.missing = null
                p.missed = 0
                p.detection = here.first
                p.patch = patch(grey, p.box)
                continue
            }
            if (!p.settled) { // it only drove through
                if (now - p.last > GAP) gone += p
                continue
            }
            // The detector misses dark vehicles now and then, so the picture itself must have changed as well,
            // and no person or other vehicle may be standing in front.
            val hidden = people.any { it.iou(p.box) > 0.1f } ||
                seen.any { (_, b) -> b.iou(p.box) > 0.1f && alike(p.patch!!, patch(grey, b)) < 0.5 }
            val now2 = patch(grey, p.box)
            if (hidden || alike(p.patch!!, now2) >= 0.5) {
                p.missing = null
                p.missed = 0
                continue
            }
            val since = p.missing ?: now.also { p.missing = it }
            p.missed++
            if (p.missed < 3 || now - since < 3) continue
            gone += p
            // The detector may have drawn two boxes around one vehicle.
            if (left.any { (b, t) -> now - t < cooldown && b.iou(p.box) > 0.3f }) continue
            left.removeAll { now - it.second >= cooldown }
            left += p.box to now
            alert = if (now - p.visited < 300) ZoneAlert(z, "The vehicle at ${z.name} has moved, soon after someone was beside it", p.detection, now, urgent = true)
            else ZoneAlert(z, "The vehicle at ${z.name} has moved", p.detection, now)
        }
        list.removeAll(gone)
        for ((d, b) in free) if (d.confidence >= VEHICLE_NEW && list.none { it.box.iou(b) >= 0.6f }) list += Parked(b, now, d).also { it.patch = patch(grey, b) }
        return alert
    }

    companion object {
        const val PERSON = "person"
        const val VEHICLE = "vehicle"
        private const val VEHICLE_SURE = 0.2f // to go on believing in one
        private const val VEHICLE_NEW = 0.35f // to start guarding it
        private const val GAP = 12.0 // the motion gate may look only every 5 seconds
        private const val SETTLE = 60.0
        private const val P = 16

        internal fun span(s: Double) = if (s < 115) "${s.roundToInt()} seconds" else "${(s / 60 + 0.1).toInt()} minutes"

        /** The part of the small grey picture inside the box, as 16 x 16 averages. */
        internal fun patch(grey: FloatArray, b: Box): FloatArray {
            val out = FloatArray(P * P)
            for (y in 0 until P) for (x in 0 until P) {
                val x0 = ((b.x1 + b.width * x / P) * GREY_W).toInt().coerceIn(0, GREY_W - 1)
                val x1 = ((b.x1 + b.width * (x + 1) / P) * GREY_W).toInt().coerceIn(x0 + 1, GREY_W)
                val y0 = ((b.y1 + b.height * y / P) * GREY_H).toInt().coerceIn(0, GREY_H - 1)
                val y1 = ((b.y1 + b.height * (y + 1) / P) * GREY_H).toInt().coerceIn(y0 + 1, GREY_H)
                var sum = 0f
                for (yy in y0 until y1) for (xx in x0 until x1) sum += grey[yy * GREY_W + xx]
                out[y * P + x] = sum / ((y1 - y0) * (x1 - x0))
            }
            return out
        }

        /** 1 for the same picture whatever its brightness, about 0 for a different one. Flat pictures can't be told apart: 1. */
        internal fun alike(a: FloatArray, b: FloatArray): Double {
            val ma = a.average()
            val mb = b.average()
            var ab = 0.0
            var aa = 0.0
            var bb = 0.0
            for (i in a.indices) { val p = a[i] - ma; val q = b[i] - mb; ab += p * q; aa += p * p; bb += q * q }
            if (sqrt(aa / a.size) < 3) return 1.0
            return if (bb < 1e-6) 0.0 else ab / sqrt(aa * bb)
        }
    }
}

/**
 * Notices that a camera looks somewhere else than before, by comparing outlines, which
 * stay where they are when the light changes. Returns true once per incident.
 */
class ViewMonitor(private val seconds: Double = 15.0, private val every: Double = 2.0) {
    private var usual: FloatArray? = null
    private var checked = 0.0
    private var since: Double? = null
    private var reported = false

    /** True while the view is not the usual one: zones do not fit then. */
    var turned = false; private set

    fun update(grey: FloatArray, now: Double): Boolean {
        if (now - checked < every) return false
        val dt = now - checked
        checked = now
        val o = outlines(grey) ?: return false // too dark or covered to say
        val u = usual ?: run { usual = o; return false }
        if (same(u, o)) {
            since = null
            turned = false
            reported = false
            val rate = min(1.0, dt / 300).toFloat() // follows the sun and parked vehicles
            for (i in u.indices) u[i] += rate * (o[i] - u[i])
            return false
        }
        val start = since ?: now.also { since = it }
        if (now - start < seconds) return false
        turned = true
        if (now - start > ACCEPT) { // nobody turned it back: this is the view from now on
            usual = o
            since = null
            turned = false
            reported = false
            return false
        }
        return !reported.also { reported = true }
    }

    companion object {
        private const val W = GREY_W / 4
        private const val H = GREY_H / 4
        private const val ACCEPT = 1800.0
        private const val REACH_X = 24
        private const val REACH_Y = 12

        /** How strongly the brightness changes at each place, limited so that one lamp does not count for everything. */
        internal fun outlines(grey: FloatArray): FloatArray? {
            val s = FloatArray(W * H)
            for (y in 0 until H) for (x in 0 until W) {
                var sum = 0f
                for (yy in 0 until 4) for (xx in 0 until 4) sum += grey[(y * 4 + yy) * GREY_W + x * 4 + xx]
                s[y * W + x] = sum / 16
            }
            val e = FloatArray(W * H)
            for (y in 1 until H - 1) for (x in 1 until W - 1) {
                val i = y * W + x
                e[i] = abs(s[i + 1] - s[i - 1]) + abs(s[i + W] - s[i - W])
            }
            val mean = e.average().toFloat()
            if (mean < 1.0f) return null
            for (i in e.indices) e[i] = min(e[i] / mean, 4f)
            return e
        }

        internal fun score(a: FloatArray, b: FloatArray, dx: Int = 0, dy: Int = 0): Double {
            var n = 0; var sa = 0.0; var sb = 0.0; var ab = 0.0; var aa = 0.0; var bb = 0.0
            for (y in max(1, 1 - dy) until min(H - 1, H - 1 - dy)) for (x in max(1, 1 - dx) until min(W - 1, W - 1 - dx)) {
                val p = a[y * W + x].toDouble()
                val q = b[(y + dy) * W + x + dx].toDouble()
                n++; sa += p; sb += q; ab += p * q; aa += p * p; bb += q * q
            }
            val va = aa - sa * sa / n
            val vb = bb - sb * sb / n
            return if (va < 1e-6 || vb < 1e-6) 0.0 else (ab - sa * sb / n) / sqrt(va * vb)
        }

        internal fun same(a: FloatArray, b: FloatArray): Boolean {
            val still = score(a, b)
            if (still >= 0.6) return true
            // Pushed a little: the old view fits clearly better when it is moved.
            for (dy in -REACH_Y..REACH_Y step 2) for (dx in -REACH_X..REACH_X step 2) {
                if (max(abs(dx), abs(dy)) > 3 && score(a, b, dx, dy) > max(0.45, still + 0.2)) return false
            }
            return still >= 0.2
        }
    }
}
