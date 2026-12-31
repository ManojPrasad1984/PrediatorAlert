package app.watchdog

import android.content.Context
import android.util.Size
import android.view.OrientationEventListener
import android.view.Surface
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import app.watchdog.core.RgbaImage
import java.util.concurrent.Executors

/** The phone's own back camera: for a truck, a shop or a house without CCTV. Call start and stop on the main thread. */
class PhoneCameraSource(private val context: Context, id: String, name: String, private val owner: LifecycleOwner, private val allowed: Boolean) :
    FrameSource(id, name) {
    private val executor = Executors.newSingleThreadExecutor()
    private var provider: ProcessCameraProvider? = null
    private var turning: OrientationEventListener? = null
    @Volatile private var stopped = false

    override fun start() {
        if (!allowed) { state = CameraState.NEEDS_TAP; return }
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (stopped) return@addListener
            try {
                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_RGBA_8888)
                    .setOutputImageRotationEnabled(true)
                    .setResolutionSelector(
                        ResolutionSelector.Builder().setResolutionStrategy(
                            ResolutionStrategy(Size(1280, 720), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER),
                        ).build(),
                    ).build()
                analysis.setAnalyzer(executor, ::read)
                provider = future.get().also {
                    it.unbindAll()
                    it.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, analysis)
                }
                turning = object : OrientationEventListener(context) {
                    override fun onOrientationChanged(degrees: Int) {
                        if (degrees == ORIENTATION_UNKNOWN) return
                        analysis.targetRotation = when (degrees) {
                            in 45..134 -> Surface.ROTATION_270
                            in 135..224 -> Surface.ROTATION_180
                            in 225..314 -> Surface.ROTATION_90
                            else -> Surface.ROTATION_0
                        }
                    }
                }.apply { enable() }
            } catch (_: Exception) {
                state = CameraState.UNREACHABLE
            }
        }, ContextCompat.getMainExecutor(context))
    }

    private fun read(proxy: ImageProxy) = proxy.use {
        val plane = it.planes[0]
        val row = it.width * 4
        val out = ByteArray(row * it.height)
        val buffer = plane.buffer
        for (y in 0 until it.height) {
            buffer.position(y * plane.rowStride)
            buffer.get(out, y * row, row)
        }
        publish(RgbaImage(it.width, it.height, out), now())
        // Holding the picture makes the camera skip the ones in between, which saves heat.
        Thread.sleep((interval * 1000).toLong().coerceIn(0, 2000))
    }

    override fun stop() {
        stopped = true
        turning?.disable()
        provider?.unbindAll()
        executor.shutdown()
    }
}
