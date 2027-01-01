package app.watchdog.core

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import ai.onnxruntime.TensorInfo
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.exp
import kotlin.math.floor
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Finds people and vehicles in two steps. YOLOX-Tiny looks at every picture and is fast, but unsure
 * in the dark. Only when it suspects a person does RF-DETR Nano, four to five times slower and much
 * better, look at the same picture, and its answer counts. Both are Apache 2.0, code and weights.
 * Not thread-safe: use from one thread.
 */
class SecurityDetector(
    env: OrtEnvironment,
    scout: ByteArray,
    judge: ByteArray,
    threads: Int = 0,
) : AutoCloseable {
    private val scout = Net(env, scout, threads)
    private val judge = Net(env, judge, threads)
    private val lastVehicleLook = HashMap<String, Double>()

    val finds = setOf(ZoneWatcher.PERSON, ZoneWatcher.VEHICLE)

    /** How often the second step ran, for the phone's own figures. */
    var looks = 0L; private set
    var secondLooks = 0L; private set

    /**
     * [vehicles]: this camera guards a parked vehicle. A dark one is found only by the second step,
     * so that runs every [VEHICLE_SECONDS] there even when nobody is about.
     */
    fun detect(img: RgbaImage, camera: String, now: Double, vehicles: Boolean = false): List<Detection> {
        looks++
        val first = look(img)
        val due = vehicles && now - (lastVehicleLook[camera] ?: -1e9) >= VEHICLE_SECONDS
        if (!due && first.none { it.species == ZoneWatcher.PERSON }) return first.filter { it.confidence >= SCOUT_VEHICLE }
        secondLooks++
        if (vehicles) lastVehicleLook[camera] = now
        val second = judge(img)
        // A person only the first step suspects stays in the list as doubtful, below every alert threshold.
        return second + first.filter { f ->
            f.species == ZoneWatcher.PERSON && second.none { it.species == f.species && YoloModel.overlap(it, f) >= 0.4f }
        }.map { it.copy(confidence = minOf(it.confidence, DOUBTFUL)) }
    }

    /** First step alone: everything it suspects. */
    fun look(img: RgbaImage): List<Detection> {
        val n = scout.size
        val scale = min(n.toFloat() / img.height, n.toFloat() / img.width)
        // Top left corner, grey 114 elsewhere, blue first, 0..255: as the model was trained.
        scout.load(img, (img.width * scale).roundToInt(), (img.height * scale).roundToInt(), true) { c, v -> if (c < 0) 114f else v }
        val p = scout.run().getValue("output")
        val found = mutableListOf<Detection>()
        var row = 0
        for (step in intArrayOf(8, 16, 32)) for (y in 0 until n / step) for (x in 0 until n / step) {
            val o = row++ * 85
            if (p[o + 4] < SUSPECT) continue
            val (cls, best) = best(p, o + 5, 80)
            val sure = best * p[o + 4]
            val name = COCO80[cls] ?: continue
            if (sure < SUSPECT) continue
            val cx = (p[o] + x) * step / scale; val cy = (p[o + 1] + y) * step / scale
            val w = exp(p[o + 2]) * step / scale / 2; val h = exp(p[o + 3]) * step / scale / 2
            found += box(name, sure, cx, cy, w, h, img)
        }
        return tidy(found)
    }

    /** Second step alone. */
    fun judge(img: RgbaImage): List<Detection> {
        judge.load(img, judge.size, judge.size, false) { c, v -> if (c < 0) 0f else (v / 255f - MEAN[c]) / STD[c] }
        val out = judge.run()
        val boxes = out.getValue("dets")
        val p = out.getValue("labels")
        val found = mutableListOf<Detection>()
        for (i in 0 until boxes.size / 4) {
            val (cls, best) = best(p, i * 91, 91)
            val name = COCO91[cls] ?: continue
            val sure = 1 / (1 + exp(-best))
            if (sure < if (name == ZoneWatcher.PERSON) SUSPECT else 0.2f) continue
            found += box(
                name, sure, boxes[i * 4] * img.width, boxes[i * 4 + 1] * img.height,
                boxes[i * 4 + 2] * img.width / 2, boxes[i * 4 + 3] * img.height / 2, img,
            )
        }
        return tidy(found)
    }

    override fun close() {
        scout.close()
        judge.close()
    }

    private fun best(p: FloatArray, from: Int, n: Int): Pair<Int, Float> {
        var at = 0
        for (c in 1 until n) if (p[from + c] > p[from + at]) at = c
        return at to p[from + at]
    }

    private fun box(name: String, sure: Float, cx: Float, cy: Float, w: Float, h: Float, img: RgbaImage) = Detection(
        name, sure, (cx - w).coerceIn(0f, img.width.toFloat()), (cy - h).coerceIn(0f, img.height.toFloat()),
        (cx + w).coerceIn(0f, img.width.toFloat()), (cy + h).coerceIn(0f, img.height.toFloat()),
    )

    private fun tidy(all: List<Detection>) = all.groupBy { it.species }.values.flatMap { YoloModel.nms(it, 0.5f) }

    private class Net(private val env: OrtEnvironment, model: ByteArray, threads: Int) : AutoCloseable {
        private val session: OrtSession = OrtSession.SessionOptions().use { opts ->
            if (threads > 0) opts.setIntraOpNumThreads(threads)
            opts.addConfigEntry("session.intra_op.allow_spinning", "0") // or idle threads heat the phone
            env.createSession(model, opts)
        }
        private val input = session.inputNames.first()
        val size = (session.inputInfo[input]!!.info as TensorInfo).shape[2].toInt()
        private val buffer = ByteBuffer.allocateDirect(3 * size * size * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
        private val plane = FloatArray(3 * size * size)

        /**
         * Scales the picture to [nw] x [nh] in the top left corner. [tone] gets the colour plane
         * (-1 for the empty part) and the value 0..255.
         */
        fun load(img: RgbaImage, nw: Int, nh: Int, blueFirst: Boolean, tone: (Int, Float) -> Float) {
            plane.fill(tone(-1, 0f))
            val xa = IntArray(nw); val xb = IntArray(nw); val fx = FloatArray(nw)
            for (x in 0 until nw) {
                val s = (x + 0.5f) * img.width / nw - 0.5f
                val i = floor(s).toInt()
                fx[x] = s - i
                xa[x] = i.coerceIn(0, img.width - 1) * 4
                xb[x] = (i + 1).coerceIn(0, img.width - 1) * 4
            }
            val d = img.data
            for (y in 0 until nh) {
                val s = (y + 0.5f) * img.height / nh - 0.5f
                val i = floor(s).toInt()
                val fy = s - i
                val r0 = i.coerceIn(0, img.height - 1) * img.width * 4
                val r1 = (i + 1).coerceIn(0, img.height - 1) * img.width * 4
                for (x in 0 until nw) for (c in 0 until 3) {
                    val p = d[r0 + xa[x] + c].toInt() and 255; val q = d[r0 + xb[x] + c].toInt() and 255
                    val r = d[r1 + xa[x] + c].toInt() and 255; val t = d[r1 + xb[x] + c].toInt() and 255
                    val up = p + (q - p) * fx[x]
                    val dn = r + (t - r) * fx[x]
                    plane[((if (blueFirst) 2 - c else c) * size + y) * size + x] = tone(c, up + (dn - up) * fy)
                }
            }
            buffer.clear(); buffer.put(plane); buffer.rewind()
        }

        fun run(): Map<String, FloatArray> {
            val n = size.toLong()
            OnnxTensor.createTensor(env, buffer, longArrayOf(1, 3, n, n)).use { t ->
                session.run(mapOf(input to t)).use { r ->
                    return r.associate { (name, v) ->
                        val b = (v as OnnxTensor).floatBuffer
                        name to FloatArray(b.remaining()).also { b.get(it) }
                    }
                }
            }
        }

        override fun close() = session.close()
    }

    private companion object {
        const val SUSPECT = 0.15f
        const val DOUBTFUL = 0.29f
        const val SCOUT_VEHICLE = 0.25f
        const val VEHICLE_SECONDS = 10.0
        val MEAN = floatArrayOf(.485f, .456f, .406f)
        val STD = floatArrayOf(.229f, .224f, .225f)
        // bicycle, car, motorcycle, bus, truck
        val COCO80 = mapOf(0 to ZoneWatcher.PERSON) + listOf(1, 2, 3, 5, 7).associateWith { ZoneWatcher.VEHICLE }
        val COCO91 = mapOf(1 to ZoneWatcher.PERSON) + listOf(2, 3, 4, 6, 8).associateWith { ZoneWatcher.VEHICLE }
    }
}
