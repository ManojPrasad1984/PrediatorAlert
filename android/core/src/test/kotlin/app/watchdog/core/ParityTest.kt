package app.watchdog.core

import ai.onnxruntime.OrtEnvironment
import org.json.JSONObject
import java.io.File
import javax.imageio.ImageIO
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Do the phone's calculations find the same things in the same photos as the PC version? */
class ParityTest {
    private val dir = System.getenv("WATCHDOG_PARITY_DIR").orEmpty()

    private fun load(f: File): RgbaImage {
        val im = ImageIO.read(f)
        val out = ByteArray(im.width * im.height * 4)
        for (y in 0 until im.height) for (x in 0 until im.width) {
            val p = im.getRGB(x, y)
            val i = (y * im.width + x) * 4
            out[i] = (p shr 16).toByte(); out[i + 1] = (p shr 8).toByte(); out[i + 2] = p.toByte()
        }
        return RgbaImage(im.width, im.height, out)
    }

    @Test fun `names in the model file are understood`() {
        assertEquals(listOf("tiger", "wild_boar"), YoloModel.parseNames("{0: 'tiger', 1: 'wild boar'}"))
    }

    @Test fun `same alerts as the PC version`() {
        if (dir.isEmpty()) return println("parity test skipped: WATCHDOG_PARITY_DIR is not set")
        val ref = JSONObject(File(dir, "ref.json").readText())
        val env = OrtEnvironment.getEnvironment()
        val setups = mapOf(
            "watchdog-v0" to (mapOf("tiger" to "tiger", "leopard" to "leopard", "bear" to "bear") to 0.45),
            "yolo11n" to (mapOf("person" to "person") to 0.5),
        )
        for ((name, setup) in setups) {
            val (classes, limit) = setup
            var same = 0; var differ = 0; var found = 0; var worst = 0.0
            var ms = 0L
            Detector(listOf(YoloModel(env, File(dir, "$name.onnx").readBytes(), classes))).use { det ->
                val photos = ref.getJSONObject(name)
                for (photo in photos.keySet().sorted()) {
                    val img = load(File(dir, "photos/$photo"))
                    val t = System.nanoTime()
                    val got = det.detect(img)
                    ms += (System.nanoTime() - t) / 1_000_000
                    val want = photos.getJSONArray(photo).map { it as org.json.JSONArray }
                    for (s in classes.keys) {
                        val a = want.filter { it.getString(0) == s }.maxOfOrNull { it.getDouble(1) } ?: 0.0
                        val b = got.filter { it.species == s }.maxOfOrNull { it.confidence.toDouble() } ?: 0.0
                        if (a >= limit) found++
                        if ((a >= limit) == (b >= limit)) same++ else { differ++; println("  $name $photo $s PC %.2f phone %.2f".format(a, b)) }
                        if (a > 0 && b > 0) worst = maxOf(worst, abs(a - b))
                    }
                }
                println("$name: $found sightings by the PC version, same answer $same, different $differ, largest confidence gap %.2f, ${ms / photos.length()} ms each".format(worst))
                assertTrue(differ <= 2)
            }
        }
    }
}
