package app.watchdog.core

import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Decides whether a picture is worth the slow detector, which keeps the phone cool.
 * Opens on movement, stays open for [holdSeconds], and always lets one picture
 * through every [forceSeconds], so an animal lying still is not missed.
 */
class MotionGate(
    private val minArea: Double = 0.0015,
    private val holdSeconds: Double = 3.0,
    private val forceSeconds: Double = 5.0,
    private val w: Int = GREY_W,
    private val h: Int = GREY_H,
) {
    private val mean = FloatArray(w * h)
    private val variance = FloatArray(w * h) { 15f }
    private var frames = 0
    private var openUntil = 0.0
    private var lastCheck = 0.0

    fun shouldDetect(grey: FloatArray, now: Double): Boolean {
        if (moving(grey)) openUntil = max(openUntil, now + holdSeconds)
        if (now <= openUntil || now - lastCheck >= forceSeconds) {
            lastCheck = now
            return true
        }
        return false
    }

    /** Keep looking while a target is in view, even if it stands still. */
    fun targetSeen(now: Double) {
        openUntil = max(openUntil, now + holdSeconds)
    }

    internal fun moving(grey: FloatArray): Boolean {
        frames++
        if (frames == 1) {
            grey.copyInto(mean)
            return true
        }
        val rate = max(0.01f, 1f / frames)
        val mask = BooleanArray(w * h)
        for (i in grey.indices) {
            val d = grey[i] - mean[i]
            mask[i] = d * d > 25f * variance[i]
            mean[i] += rate * d
            variance[i] = (variance[i] + rate * (d * d - variance[i])).coerceIn(4f, 75f)
        }
        if (frames <= 5) return true
        // Remove specks, then join what is left.
        return largestPatch(dilate(dilate(erode(mask)))) >= minArea * w * h
    }

    private fun erode(m: BooleanArray) = BooleanArray(w * h).also { out ->
        for (y in 1 until h - 1) for (x in 1 until w - 1) {
            var all = true
            loop@ for (dy in -1..1) for (dx in -1..1) if (!m[(y + dy) * w + x + dx]) { all = false; break@loop }
            out[y * w + x] = all
        }
    }

    private fun dilate(m: BooleanArray) = BooleanArray(w * h).also { out ->
        for (y in 0 until h) for (x in 0 until w) if (m[y * w + x]) {
            for (ny in max(0, y - 1)..min(h - 1, y + 1)) for (nx in max(0, x - 1)..min(w - 1, x + 1)) out[ny * w + nx] = true
        }
    }

    private fun largestPatch(m: BooleanArray): Int {
        val stack = IntArray(w * h)
        var best = 0
        for (start in m.indices) {
            if (!m[start]) continue
            var top = 0
            var area = 0
            stack[top++] = start
            m[start] = false
            while (top > 0) {
                val p = stack[--top]
                area++
                val x = p % w
                val y = p / w
                for (ny in max(0, y - 1)..min(h - 1, y + 1)) for (nx in max(0, x - 1)..min(w - 1, x + 1)) {
                    val q = ny * w + nx
                    if (m[q]) { m[q] = false; stack[top++] = q }
                }
            }
            best = max(best, area)
        }
        return best
    }
}

/** Notices a camera that is suddenly covered. Returns true once per incident. */
class CoverMonitor(private val seconds: Double = 10.0, private val minDetail: Double = 12.0) {
    private var usual: Double? = null
    private var last = 0.0
    private var since: Double? = null
    private var reported = false
    var covered = false; private set

    fun update(grey: FloatArray, now: Double): Boolean {
        var sum = 0.0
        var squares = 0.0
        for (v in grey) { sum += v; squares += v.toDouble() * v }
        val avg = sum / grey.size
        val detail = sqrt(max(0.0, squares / grey.size - avg * avg))
        val before = usual
        if (before == null) {
            usual = detail
            last = now
            return false
        }
        covered = before >= minDetail && detail < before * 0.25
        var result = false
        if (covered) {
            val start = since ?: now.also { since = it }
            if (!reported && now - start >= seconds) { reported = true; result = true }
        } else {
            since = null
            reported = false
            usual = before + min(1.0, max(0.0, now - last) / 60.0) * (detail - before)
        }
        last = now
        return result
    }
}
