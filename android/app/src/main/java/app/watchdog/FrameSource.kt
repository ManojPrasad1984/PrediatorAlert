package app.watchdog

import app.watchdog.core.RgbaImage

class Frame(val image: RgbaImage, val time: Double)

enum class CameraState(val label: String) {
    CONNECTING("Connecting"),
    LIVE("Live"),
    UNREACHABLE("Not reachable, trying again"),
    PASSWORD_REFUSED("Password refused. Stopped, so the recorder does not lock"),
    NO_SUCH_CAMERA("The recorder has no camera with this number"),
    NEEDS_TAP("Open the app to turn the camera on"),
}

/** A camera that keeps only its newest picture. */
abstract class FrameSource(val id: String, val name: String) {
    /** Seconds between pictures worth converting. Longer when the phone is hot. */
    @Volatile var interval = 1 / 3.0
    @Volatile var state = CameraState.CONNECTING
        protected set
    @Volatile var lastFrame = 0.0
        private set
    @Volatile private var latest: Frame? = null

    protected fun due(now: Double) = now - lastFrame >= interval

    protected fun publish(image: RgbaImage, now: Double) {
        latest = Frame(image, now)
        lastFrame = now
        state = CameraState.LIVE
    }

    /** The newest picture, once. */
    fun take(): Frame? = latest?.also { latest = null }

    abstract fun start()
    abstract fun stop()
}

fun now() = System.currentTimeMillis() / 1000.0
