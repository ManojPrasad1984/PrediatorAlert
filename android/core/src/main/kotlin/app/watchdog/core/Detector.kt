package app.watchdog.core

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** Box is in pixels of the original picture. */
data class Detection(
    val species: String,
    val confidence: Float,
    val x1: Float,
    val y1: Float,
    val x2: Float,
    val y2: Float,
)

/** The picture scaled and padded to the square the model expects. */
class Letterbox(val size: Int) {
    val buffer: FloatBuffer =
        ByteBuffer.allocateDirect(3 * size * size * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
    var scale = 1f; private set
    var left = 0; private set
    var top = 0; private set
    private val plane = FloatArray(3 * size * size)

    /** Same arithmetic as the PC version (OpenCV INTER_LINEAR, grey 114 padding). */
    fun load(img: RgbaImage) {
        scale = min(size.toFloat() / img.height, size.toFloat() / img.width)
        val nh = (img.height * scale).roundToInt()
        val nw = (img.width * scale).roundToInt()
        top = (size - nh) / 2
        left = (size - nw) / 2
        plane.fill(114f / 255f)

        val xa = IntArray(nw)
        val xb = IntArray(nw)
        val fx = FloatArray(nw)
        for (x in 0 until nw) {
            val s = (x + 0.5f) * img.width / nw - 0.5f
            val i = floor(s).toInt()
            fx[x] = s - i
            xa[x] = i.coerceIn(0, img.width - 1) * 4
            xb[x] = (i + 1).coerceIn(0, img.width - 1) * 4
        }
        val d = img.data
        val area = size * size
        for (y in 0 until nh) {
            val s = (y + 0.5f) * img.height / nh - 0.5f
            val i = floor(s).toInt()
            val fy = s - i
            val r0 = i.coerceIn(0, img.height - 1) * img.width * 4
            val r1 = (i + 1).coerceIn(0, img.height - 1) * img.width * 4
            val row = (top + y) * size + left
            for (x in 0 until nw) {
                val a = r0 + xa[x]
                val b = r0 + xb[x]
                val c = r1 + xa[x]
                val e = r1 + xb[x]
                val wx = fx[x]
                for (ch in 0 until 3) {
                    val p = d[a + ch].toInt() and 255
                    val q = d[b + ch].toInt() and 255
                    val r = d[c + ch].toInt() and 255
                    val t = d[e + ch].toInt() and 255
                    val up = p + (q - p) * wx
                    val dn = r + (t - r) * wx
                    plane[ch * area + row + x] = (up + (dn - up) * fy) / 255f
                }
            }
        }
        buffer.clear()
        buffer.put(plane)
        buffer.rewind()
    }
}

/**
 * One YOLO model exported to ONNX.
 * [classMap] turns the model's names into ours; anything not listed is ignored.
 */
class YoloModel(
    private val env: OrtEnvironment,
    model: ByteArray,
    classMap: Map<String, String>,
    threads: Int = 0,
    private val minConfidence: Float = 0.25f,
    private val iou: Float = 0.45f,
) : AutoCloseable {
    private val session: OrtSession
    private val inputName: String
    private val species: Array<String?> // by class number
    val inputSize: Int

    init {
        session = OrtSession.SessionOptions().use { opts ->
            if (threads > 0) opts.setIntraOpNumThreads(threads)
            // Idle worker threads would otherwise keep spinning and heat the phone.
            opts.addConfigEntry("session.intra_op.allow_spinning", "0")
            env.createSession(model, opts)
        }
        inputName = session.inputNames.first()
        val shape = (session.inputInfo[inputName]!!.info as ai.onnxruntime.TensorInfo).shape
        inputSize = shape[2].toInt()
        val names = parseNames(session.metadata.customMetadata["names"].orEmpty())
        species = Array(names.size) { classMap[names[it]] }
        require(species.any { it != null }) { "The model knows none of ${classMap.keys}" }
    }

    fun detect(box: Letterbox, width: Int, height: Int): List<Detection> {
        require(box.size == inputSize)
        val shape = longArrayOf(1, 3, inputSize.toLong(), inputSize.toLong())
        box.buffer.rewind()
        OnnxTensor.createTensor(env, box.buffer, shape).use { input ->
            session.run(mapOf(inputName to input)).use { result ->
                val out = result[0] as OnnxTensor
                val n = out.info.shape[2].toInt()
                val rows = out.info.shape[1].toInt()
                val pred = FloatArray(n * rows)
                out.floatBuffer.get(pred)
                return decode(pred, rows, n, box, width, height)
            }
        }
    }

    private fun decode(p: FloatArray, rows: Int, n: Int, lb: Letterbox, width: Int, height: Int): List<Detection> {
        val found = HashMap<Int, MutableList<Detection>>()
        for (i in 0 until n) {
            var best = 0f
            var cls = -1
            for (c in 0 until rows - 4) { // best over all classes, so a dog is not reported as a leopard
                val v = p[(4 + c) * n + i]
                if (v > best) { best = v; cls = c }
            }
            if (best < minConfidence || cls < 0) continue
            val name = species[cls] ?: continue
            val cx = p[i]; val cy = p[n + i]; val w = p[2 * n + i]; val h = p[3 * n + i]
            found.getOrPut(cls) { mutableListOf() } += Detection(name, best, cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        }
        return found.values.flatMap { nms(it, iou) }.map {
            it.copy(
                x1 = ((it.x1 - lb.left) / lb.scale).coerceIn(0f, width.toFloat()),
                x2 = ((it.x2 - lb.left) / lb.scale).coerceIn(0f, width.toFloat()),
                y1 = ((it.y1 - lb.top) / lb.scale).coerceIn(0f, height.toFloat()),
                y2 = ((it.y2 - lb.top) / lb.scale).coerceIn(0f, height.toFloat()),
            )
        }
    }

    override fun close() = session.close()

    companion object {
        /** Ultralytics stores names as a Python dict: {0: 'tiger', 1: 'leopard'} */
        fun parseNames(text: String): List<String> =
            Regex("""(\d+)\s*:\s*(?:'([^']*)'|"([^"]*)")""").findAll(text)
                .map { it.groupValues[1].toInt() to (it.groupValues[2] + it.groupValues[3]) }
                .sortedBy { it.first }.map { it.second.trim().lowercase().replace(' ', '_').replace('-', '_') }
                .toList()

        fun nms(all: List<Detection>, iou: Float): List<Detection> {
            val keep = mutableListOf<Detection>()
            for (d in all.sortedByDescending { it.confidence }) if (keep.none { overlap(it, d) > iou }) keep += d
            return keep
        }

        internal fun overlap(a: Detection, b: Detection): Float {
            val w = min(a.x2, b.x2) - max(a.x1, b.x1)
            val h = min(a.y2, b.y2) - max(a.y1, b.y1)
            if (w <= 0 || h <= 0) return 0f
            val inter = w * h
            return inter / ((a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter)
        }
    }
}

/**
 * What the phone looks with: our own model for animals, and [security] for people and vehicles.
 * Only what a camera needs runs. Not thread-safe: use from one thread.
 */
class Detector(private val animals: YoloModel?, val security: SecurityDetector?) : AutoCloseable {
    private val box = animals?.let { Letterbox(it.inputSize) }

    fun detect(img: RgbaImage, camera: String, now: Double, animals: Boolean, people: Boolean, vehicles: Boolean): List<Detection> = buildList {
        if (animals && this@Detector.animals != null) addAll(animals(img))
        if ((people || vehicles) && security != null) addAll(security.detect(img, camera, now, vehicles))
    }

    fun animals(img: RgbaImage): List<Detection> {
        box!!.load(img)
        return animals!!.detect(box, img.width, img.height)
    }

    override fun close() {
        animals?.close()
        security?.close()
    }
}
