package app.watchdog

import android.app.ActivityManager
import android.content.Context
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.rtsp.RtspMediaSource
import app.watchdog.core.Login
import app.watchdog.core.LoginGuard

/** One camera of a recorder, or an IP camera, over the local network. Reconnects for ever, except after a refused password. */
@OptIn(UnstableApi::class)
class RtspSource(private val context: Context, name: String, private val url: String, private val guard: LoginGuard) :
    FrameSource(name) {
    private val thread = HandlerThread("cam-$name").apply { start() }
    private val handler = Handler(thread.looper)
    private var player: ExoPlayer? = null
    private var reader: GlFrameReader? = null
    private var wait = 1000L
    private var connectedAt = 0.0
    @Volatile private var stopped = false

    override fun start() { handler.post(::connect) }

    override fun stop() {
        stopped = true
        handler.removeCallbacksAndMessages(null)
        handler.post { close(); thread.quitSafely() }
    }

    private fun connect() {
        if (stopped) return
        close()
        when (guard.check(url)) { // the only place where a password can be wrong, and only once
            Login.REFUSED -> { state = CameraState.PASSWORD_REFUSED; return }
            Login.UNREACHABLE -> return retry(CameraState.UNREACHABLE)
            Login.NO_CAMERA -> return retry(CameraState.NO_SUCH_CAMERA)
            Login.OK, Login.UNKNOWN -> Unit
        }
        try {
            open()
        } catch (e: RuntimeException) {
            Log.w(TAG, "$name: ${e.javaClass.simpleName}")
            return retry(CameraState.UNREACHABLE)
        }
        connectedAt = now()
        handler.postDelayed(::checkAlive, 5000)
    }

    private fun open() {
        val frames = GlFrameReader(handler, pictureWidth(context), due = { due(now()) }) {
            wait = 1000L
            publish(it, now())
        }
        reader = frames
        val source = RtspMediaSource.Factory()
            .setForceUseRtpTcp(true) // UDP loses packets on busy Wi-Fi and gives grey smeared pictures
            .setTimeoutMs(10_000)
            .createMediaSource(MediaItem.fromUri(url))
        player = ExoPlayer.Builder(context)
            .setLooper(thread.looper)
            .setLoadControl(DefaultLoadControl.Builder().setBufferDurationsMs(1000, 3000, 250, 500).build())
            .build().apply {
                trackSelectionParameters = trackSelectionParameters.buildUpon()
                    .setTrackTypeDisabled(C.TRACK_TYPE_AUDIO, true).build()
                addListener(object : Player.Listener {
                    override fun onVideoSizeChanged(size: VideoSize) = frames.size(size.width, size.height)
                    override fun onPlayerError(error: PlaybackException) {
                        Log.w(TAG, "$name: ${error.errorCodeName}") // never the message: it can hold the address
                        handler.post { retry(CameraState.UNREACHABLE) }
                    }
                    override fun onPlaybackStateChanged(s: Int) {
                        if (s == Player.STATE_ENDED) handler.post { retry(CameraState.UNREACHABLE) }
                    }
                })
                setVideoSurface(frames.surface)
                setMediaSource(source)
                playWhenReady = true
                prepare()
            }
    }

    /** Recorders sometimes keep the connection open but stop sending. */
    private fun checkAlive() {
        if (stopped || player == null) return
        if (now() - maxOf(lastFrame, connectedAt) > 20) retry(CameraState.UNREACHABLE)
        else handler.postDelayed(::checkAlive, 5000)
    }

    private fun retry(why: CameraState) {
        close()
        if (stopped) return
        state = why
        handler.removeCallbacksAndMessages(null)
        handler.postDelayed(::connect, wait)
        wait = minOf(wait * 2, 60_000L)
    }

    private fun close() {
        player?.release()
        player = null
        reader?.release()
        reader = null
    }

    private companion object { const val TAG = "WatchDog" }
}

/** The model looks at 640 pixels, so a phone with little memory loses almost nothing with smaller pictures. */
private fun pictureWidth(context: Context): Int {
    val memory = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
    return if (memory.totalMem < 5_000_000_000L) 1280 else 1920
}
