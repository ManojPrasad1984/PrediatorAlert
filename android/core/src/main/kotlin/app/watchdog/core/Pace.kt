package app.watchdog.core

/**
 * How long one camera waits between checks. When the phone cannot keep up, every camera is
 * checked less often, and that has to be visible: a gap nobody knows about is a missed animal.
 */
class Pace(private val limit: Double = 2.0, private val hold: Double = 30.0) {
    /** Usual seconds between checks lately, or 0 before the second check. */
    var seconds = 0.0; private set
    var behind = false; private set
    private var last = 0.0
    private var changing: Double? = null

    /** Call for each picture looked at. */
    fun checked(now: Double) {
        if (last > 0) {
            val gap = now - last
            // A gap over 15 seconds is a lost camera, which is reported as offline instead.
            if (gap in 0.0..15.0) seconds = if (seconds == 0.0) gap else seconds * 0.9 + gap * 0.1
        }
        last = now
        if ((seconds > limit) == behind) {
            changing = null
        } else {
            val since = changing ?: now.also { changing = it }
            if (now - since >= hold) { behind = !behind; changing = null }
        }
    }
}
