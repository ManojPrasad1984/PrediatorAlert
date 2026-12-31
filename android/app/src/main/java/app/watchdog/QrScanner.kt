package app.watchdog

import android.content.Context
import android.graphics.Bitmap
import android.util.Size
import android.widget.ImageView
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import java.util.concurrent.Executors

/** Shows the back camera in [view] and calls [onText] on the main thread with every QR code it reads. */
class QrScanner(private val context: Context, private val view: ImageView, private val onText: (String) -> Unit, private val onProblem: () -> Unit) : LifecycleOwner {
    override val lifecycle = LifecycleRegistry(this)
    private val executor = Executors.newSingleThreadExecutor()
    private val reader = QRCodeReader()
    private var provider: ProcessCameraProvider? = null
    private var analysis: ImageAnalysis? = null
    @Volatile private var stopped = false

    fun start() {
        lifecycle.currentState = Lifecycle.State.RESUMED
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (stopped) return@addListener
            try {
                val a = ImageAnalysis.Builder().setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_RGBA_8888).setOutputImageRotationEnabled(true)
                    .setResolutionSelector(
                        ResolutionSelector.Builder().setResolutionStrategy(
                            ResolutionStrategy(Size(1280, 720), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER),
                        ).build(),
                    ).build()
                a.setAnalyzer(executor, ::read)
                analysis = a
                provider = future.get().also { it.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, a) }
            } catch (_: Exception) {
                onProblem()
            }
        }, ContextCompat.getMainExecutor(context))
    }

    private fun read(proxy: ImageProxy) = proxy.use {
        val bitmap: Bitmap = it.toBitmap()
        val text = decode(bitmap)
        val small = Bitmap.createScaledBitmap(bitmap, 540, bitmap.height * 540 / bitmap.width, true)
        view.post {
            if (stopped) return@post
            view.setImageBitmap(small)
            text?.let(onText)
        }
        Unit
    }

    private fun decode(b: Bitmap): String? {
        val pixels = IntArray(b.width * b.height)
        b.getPixels(pixels, 0, b.width, 0, 0, b.width, b.height)
        val grey = ByteArray(pixels.size) { i -> val p = pixels[i]; (((p shr 16 and 255) * 77 + (p shr 8 and 255) * 150 + (p and 255) * 29) shr 8).toByte() }
        val source = PlanarYUVLuminanceSource(grey, b.width, b.height, 0, 0, b.width, b.height, false)
        return try {
            reader.decode(BinaryBitmap(HybridBinarizer(source)), mapOf(DecodeHintType.TRY_HARDER to true, DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE))).text
        } catch (_: ReaderException) {
            null
        } finally {
            reader.reset()
        }
    }

    fun stop() {
        if (stopped) return
        stopped = true
        analysis?.let { provider?.unbind(it) }
        lifecycle.currentState = Lifecycle.State.DESTROYED
        executor.shutdown()
    }
}
