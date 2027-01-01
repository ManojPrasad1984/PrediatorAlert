package app.watchdog

import android.app.ActivityManager
import android.content.Context
import android.media.MediaCodec
import android.media.MediaFormat
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import app.watchdog.core.CameraException
import app.watchdog.core.Codec
import app.watchdog.core.Depacketizer
import app.watchdog.core.LagGuard
import app.watchdog.core.Login
import app.watchdog.core.LoginGuard
import app.watchdog.core.RtspClient
import app.watchdog.core.VideoPicture
import app.watchdog.core.pictureSize
import java.io.IOException
import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** One camera of a recorder, or an IP camera, over the local network. Reconnects for ever, except after a refused password. */
class RtspSource(context: Context, id: String, name: String, private val url: String, private val guard: LoginGuard) : FrameSource(id, name) {
    private val maxWidth = pictureWidth(context)
    @Volatile private var stopped = false
    @Volatile private var client: RtspClient? = null
    private lateinit var reader: Thread

    override fun start() {
        reader = thread(name = "cam-$name") { run() }
    }

    override fun stop() {
        stopped = true
        client?.close() // ends a wait for the network
        reader.interrupt() // ends a wait between two tries
    }

    private fun run() {
        var wait = 1000L
        while (!stopped) {
            val began = now()
            try {
                state = CameraState.CONNECTING.takeIf { lastFrame == 0.0 && wait == 1000L } ?: state
                val c = guard.open(url)
                client = c
                if (stopped) c.close()
                Decoder(c).use { d -> c.play(d::picture) }
            } catch (e: CameraException) {
                state = when (e.login) {
                    Login.REFUSED -> CameraState.PASSWORD_REFUSED
                    Login.NO_CAMERA -> CameraState.NO_SUCH_CAMERA
                    else -> CameraState.UNREACHABLE
                }
                if (e.login == Login.REFUSED) return
            } catch (e: IOException) {
                if (!stopped) Log.w(TAG, "$name: connection ended (${e.javaClass.simpleName})")
            } catch (e: RuntimeException) { // the decoder: too many videos at once, or a broken one
                Log.w(TAG, "$name: decoder ${e.javaClass.simpleName}")
            } catch (_: InterruptedException) { // stopped while it was starting
                return
            } finally {
                client?.close()
                client = null
            }
            if (stopped) return
            if (state == CameraState.LIVE || state == CameraState.CONNECTING) state = CameraState.UNREACHABLE
            wait = if (lastFrame > began) 1000L else minOf(wait * 2, 60_000L)
            try { Thread.sleep(wait) } catch (_: InterruptedException) { return }
        }
    }

    /** Uses the phone's video chip. Every picture is decoded, but only the ones that are due are copied out. */
    private inner class Decoder(private val client: RtspClient) : AutoCloseable {
        private val graphics = HandlerThread("gl-$name").apply { start() }
        private val handler = Handler(graphics.looper)
        private val frames: GlFrameReader = try {
            onGraphics { GlFrameReader(handler, maxWidth) { publish(it, now()) } }
        } catch (e: Exception) {
            graphics.quitSafely()
            throw e
        }
        private var codec: MediaCodec? = null
        private val info = MediaCodec.BufferInfo()
        private val lag = LagGuard()
        private var shown = 0.0
        private var fed = 0L

        fun picture(p: VideoPicture) {
            if (lag.skip(p, now())) return
            val c = codec ?: (if (p.key) begin(p) else null)?.also { codec = it } ?: return
            var tries = 0
            while (true) {
                drain(c)
                val i = c.dequeueInputBuffer(10_000)
                if (i >= 0) {
                    c.getInputBuffer(i)!!.put(p.data)
                    c.queueInputBuffer(i, 0, p.data.size, fed++ * 1000, 0)
                    break
                }
                if (++tries > 500) throw IllegalStateException("The decoder hangs")
            }
            drain(c)
        }

        private fun begin(p: VideoPicture): MediaCodec? {
            val sets = Depacketizer.parameterSets(client.codec, p.data).ifEmpty { client.parameterSets }
            if (sets.isEmpty()) return null
            val (w, h) = pictureSize(client.codec, sets) ?: (1920 to 1080)
            val type = if (client.codec == Codec.H264) MediaFormat.MIMETYPE_VIDEO_AVC else MediaFormat.MIMETYPE_VIDEO_HEVC
            val format = MediaFormat.createVideoFormat(type, w, h)
            fun joined(l: List<ByteArray>) = ByteBuffer.wrap(l.fold(ByteArray(0)) { a, b -> a + b })
            if (client.codec == Codec.H264) {
                val (first, rest) = sets.partition { it[4].toInt() and 31 == 7 }
                format.setByteBuffer("csd-0", joined(first))
                format.setByteBuffer("csd-1", joined(rest))
            } else {
                format.setByteBuffer("csd-0", joined(sets))
            }
            format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, maxOf(w * h, 512 * 1024))
            val c = MediaCodec.createDecoderByType(type)
            try {
                c.configure(format, frames.surface, null, 0)
                c.start()
            } catch (e: RuntimeException) {
                c.release()
                throw e
            }
            return c
        }

        private fun drain(c: MediaCodec) {
            while (true) {
                val i = c.dequeueOutputBuffer(info, 0)
                if (i == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val f = c.outputFormat
                    val w = if (f.containsKey("crop-right")) f.getInteger("crop-right") - f.getInteger("crop-left") + 1 else f.getInteger(MediaFormat.KEY_WIDTH)
                    val h = if (f.containsKey("crop-bottom")) f.getInteger("crop-bottom") - f.getInteger("crop-top") + 1 else f.getInteger(MediaFormat.KEY_HEIGHT)
                    onGraphics { frames.size(w, h) }
                } else if (i >= 0) {
                    val t = now()
                    val due = t - shown >= interval
                    if (due) shown = t
                    c.releaseOutputBuffer(i, due)
                } else if (i == MediaCodec.INFO_TRY_AGAIN_LATER) {
                    return
                }
            }
        }

        private fun <T> onGraphics(work: () -> T): T {
            var result: Result<T>? = null
            val done = CountDownLatch(1)
            handler.post { result = runCatching(work); done.countDown() }
            check(done.await(10, TimeUnit.SECONDS)) { "The graphics chip does not answer" }
            return result!!.getOrThrow()
        }

        override fun close() {
            codec?.let { c ->
                try { c.stop() } catch (_: RuntimeException) {}
                c.release()
            }
            handler.post { frames.release(); graphics.quitSafely() }
        }
    }

    private companion object { const val TAG = "WatchDog" }
}

/** The model looks at 640 pixels, so a phone with little memory loses almost nothing with smaller pictures. */
private fun pictureWidth(context: Context): Int {
    val memory = ActivityManager.MemoryInfo().also { context.getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
    return if (memory.totalMem < 5_000_000_000L) 1280 else 1920
}
