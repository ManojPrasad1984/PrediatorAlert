package app.watchdog.core

import java.time.ZoneId
import java.time.ZonedDateTime
import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertTrue

class ZonesTest {
    private val ist = ZoneId.of("Asia/Kolkata")
    private val night = ZonedDateTime.of(2026, 12, 31, 23, 0, 0, 0, ist).toEpochSecond().toDouble()
    private val noon = night - 11 * 3600

    private fun rect(x1: Float, y1: Float, x2: Float, y2: Float) = listOf(Point(x1, y1), Point(x2, y1), Point(x2, y2), Point(x1, y2))
    private fun yard(watch: Watch = Watch.ENTER, seconds: Double = 30.0) =
        Zone("z", "the yard", watch, rect(.5f, .5f, 1f, 1f), 22 * 60, 6 * 60, seconds)
    private fun watcher(vararg z: Zone) = ZoneWatcher(z.toList()) { ist }

    /** A person with feet at x,y, in a 1000 x 1000 picture. */
    private fun person(x: Float, y: Float, c: Float = .8f, h: Float = .2f) =
        Detection("person", c, (x - h / 5) * 1000, (y - h) * 1000, (x + h / 5) * 1000, y * 1000)
    private fun car(x: Float, c: Float = .8f) = Detection("vehicle", c, x * 1000, 600f, (x + .2f) * 1000, 800f)

    private val empty = scene(1)
    private fun scene(seed: Int, blocks: Int = 60) = FloatArray(GREY_W * GREY_H) { 90f }.also { g ->
        val r = Random(seed)
        repeat(blocks) { paint(g, r.nextFloat() * .9f, r.nextFloat() * .9f, .05f + r.nextFloat() * .1f, .05f + r.nextFloat() * .15f, 40f + r.nextFloat() * 120f) }
    }
    private fun paint(g: FloatArray, x: Float, y: Float, w: Float, h: Float, v: Float) {
        for (yy in (y * GREY_H).toInt() until minOf(GREY_H, ((y + h) * GREY_H).toInt()))
            for (xx in (x * GREY_W).toInt() until minOf(GREY_W, ((x + w) * GREY_W).toInt())) g[yy * GREY_W + xx] = v
    }
    private fun withCar(x: Float) = empty.copyOf().also { paint(it, x, .6f, .2f, .2f, 200f); paint(it, x + .03f, .62f, .1f, .06f, 20f); paint(it, x + .02f, .75f, .05f, .05f, 10f) }
    private fun noisy(g: FloatArray, seed: Int, by: Float = 6f, gain: Float = 1f) = Random(seed).let { r -> FloatArray(g.size) { (g[it] * gain + (r.nextFloat() - .5f) * 2 * by).coerceIn(0f, 255f) } }

    private fun ZoneWatcher.see(t: Double, vararg d: Detection, grey: FloatArray = empty, clear: Boolean = true) =
        update(d.toList(), 1000, 1000, grey, t, clear)

    @Test fun `polygon with a notch`() {
        val l = Zone("l", "L", Watch.ENTER, listOf(Point(0f, 0f), Point(1f, 0f), Point(1f, .5f), Point(.5f, .5f), Point(.5f, 1f), Point(0f, 1f)))
        assertTrue(l.contains(.9f, .4f)); assertTrue(l.contains(.2f, .9f)); assertFalse(l.contains(.9f, .9f))
        assertTrue(Zone("a", "all", Watch.ENTER).contains(.9f, .9f))
    }

    @Test fun `entering counts only in the hours and only with the feet inside`() {
        val w = watcher(yard())
        assertFalse(w.armed(noon)); assertEquals(setOf("person"), w.wanted(night))
        assertEquals(0, (0..9).sumOf { w.see(noon + it, person(.7f, .8f)).size })
        // Walks past in front of it: body over the zone, feet outside.
        assertEquals(0, (0..9).sumOf { w.see(night + it, person(.45f, .8f)).size })
        val fired = (20..29).map { w.see(night + it, person(.7f, .8f)) }
        assertEquals(1, fired.indexOfFirst { it.isNotEmpty() })
        assertEquals(1, fired.sumOf { it.size })
        assertEquals("Someone is in the yard", fired[1][0].text)
    }

    @Test fun `one false sighting is not enough, unsure ones need three`() {
        val w = watcher(yard())
        assertEquals(0, (0..50).sumOf { if (it % 15 == 0) w.see(night + it, person(.7f, .8f, .9f)).size else w.see(night + it).size })
        val fired = (100..105).map { w.see(night + it, person(.7f, .8f, .45f)).size }
        assertEquals(2, fired.indexOf(1))
        assertEquals(0, (200..210).sumOf { w.see(night + it, person(.7f, .8f, .25f)).size })
    }

    @Test fun `staying is counted for each person, not for a busy door`() {
        val w = watcher(yard(Watch.STAY, 30.0))
        // Another person hurries through every 5 seconds, from left to right.
        assertEquals(0, (0..100).sumOf { w.see(night + it, person(.3f + .2f * (it % 5), .8f)).size })
        val w2 = watcher(yard(Watch.STAY, 30.0))
        // Stays and moves about, and the detector misses every third look.
        val fired = (0..60).map { if (it % 3 == 2) w2.see(night + it) else w2.see(night + it, person(.7f + .02f * (it % 4), .8f)) }
        assertEquals(30, fired.indexOfFirst { it.isNotEmpty() })
        assertEquals("Someone has been at the yard for 30 seconds", fired[30][0].text)
        assertEquals(1, fired.sumOf { it.size })
    }

    @Test fun `someone who stays is reported again after a quarter of an hour`() {
        val w = watcher(yard())
        val all = (0..1000 step 4).flatMap { w.see(night + it, person(.7f, .8f)) }
        // At once, pressing after 3 minutes, and again a quarter of an hour later would be at 1080 seconds.
        assertEquals(listOf("Someone is in the yard", "Someone is still in the yard, after 3 minutes"), all.map { it.text })
        assertEquals(listOf(false, true), all.map { it.urgent })
        assertEquals(1, (1004..1100 step 4).sumOf { w.see(night + it, person(.7f, .8f)).size })
    }

    @Test fun `a second person makes it urgent, a passer-by does not`() {
        val w = watcher(yard(Watch.STAY, 20.0))
        val a = person(.6f, .8f)
        val fired = (0..60).flatMap { t ->
            val more = if (t >= 30) arrayOf(person(.9f, .8f)) else if (t == 15) arrayOf(person(.95f, .8f)) else arrayOf()
            w.see(night + t, a, *more)
        }
        assertEquals(listOf("Someone has been at the yard for 20 seconds", "2 people have been at the yard for 40 seconds"), fired.map { it.text })
        assertEquals(listOf(false, true), fired.map { it.urgent })
    }

    @Test fun `a vehicle that moves after someone was beside it is urgent`() {
        fun run(x: Float) = watcher(yard(Watch.PARKED)).let { w ->
            (0..100).flatMap { t ->
                val who = if (t in 75..80) arrayOf(person(x, .82f)) else arrayOf()
                if (t < 85) w.see(night + t, car(.6f), *who, grey = withCar(.6f)) else w.see(night + t, *who)
            }
        }
        assertEquals(listOf("The vehicle at the yard has moved, soon after someone was beside it"), run(.57f).map { it.text })
        assertEquals(listOf(false), run(.2f).map { it.urgent })
    }

    @Test fun `a faint person is a question, never an alert, and the same bush is asked about once`() {
        val w = watcher(yard())
        var asked = 0
        for (t in 0..3000) {
            assertEquals(0, w.see(night + t, person(.7f, .8f, .2f)).size)
            asked += w.doubts.size
            if (t < 2) assertEquals(0, asked)
        }
        assertEquals(1, asked)
        // Somewhere else in the yard later, but not outside it, not once only, and not beside a clear person.
        fun ask(from: Int, vararg d: Detection) = (0..9).sumOf { w.see(night + from + it, *d); w.doubts.size }
        assertEquals(1, ask(3100, person(.9f, .9f, .2f)))
        assertEquals(0, ask(3600, person(.2f, .9f, .2f)))
        assertEquals(0, ask(4100, person(.6f, .6f, .2f), person(.8f, .9f)))
    }

    @Test fun `standing beside an upright tank counts as being at it`() {
        val tank = Zone("t", "the diesel tank", Watch.STAY, rect(.5f, .6f, .6f, .7f), seconds = 5.0)
        assertEquals(1, watcher(tank).let { w -> (0..8).sumOf { w.see(night + it, person(.55f, .8f, h = .3f)).size } })
        assertEquals(0, watcher(tank).let { w -> (0..8).sumOf { w.see(night + it, person(.8f, .8f, h = .3f)).size } })
    }

    @Test fun `a parked vehicle that leaves is reported once`() {
        val w = watcher(yard(Watch.PARKED))
        assertEquals(setOf("vehicle"), w.wanted(night))
        val there = withCar(.6f)
        // Missed by the detector most of the time, and the lights go down: no alert.
        assertEquals(0, (0..200).sumOf { t ->
            val g = noisy(there, t, gain = if (t > 120) .4f else 1f)
            if (t < 70 || t % 11 == 0) w.see(night + t, car(.6f), grey = g).size else w.see(night + t, grey = g).size
        })
        val fired = (201..230).map { w.see(night + it, grey = noisy(empty, it)) }
        assertEquals(3, fired.indexOfFirst { it.isNotEmpty() })
        assertEquals("The vehicle at the yard has moved", fired[3][0].text)
        assertEquals(1, fired.sumOf { it.size })
    }

    @Test fun `a vehicle pushed aside is reported, one that drives through or is hidden is not`() {
        fun parked() = watcher(yard(Watch.PARKED)).also { w -> for (t in 0..70) assertEquals(0, w.see(night + t, car(.6f), grey = withCar(.6f)).size) }
        assertEquals(1, parked().let { w -> (71..90).sumOf { w.see(night + it, car(.75f), grey = withCar(.75f)).size } })
        val front = withCar(.6f).also { paint(it, .6f, .4f, .2f, .5f, 30f) }
        assertEquals(0, parked().let { w -> (71..90).sumOf { w.see(night + it, person(.7f, .9f, h = .5f), grey = front).size } })
        // Another vehicle stops in front: nothing. When it leaves and the first one is gone too: an alert.
        parked().let { w ->
            val other = empty.copyOf().also { paint(it, .68f, .6f, .2f, .2f, 120f); paint(it, .8f, .6f, .04f, .2f, 250f) }
            assertEquals(0, (71..90).sumOf { w.see(night + it, car(.68f), grey = other).size })
            assertEquals(1, (91..100).sumOf { w.see(night + it).size })
        }
        assertEquals(0, parked().let { w -> (71..90).sumOf { w.see(night + it, grey = scene(5), clear = false).size } })
        assertEquals(0, watcher(yard(Watch.PARKED)).let { w -> (0..20).sumOf { w.see(night + it, *(if (it < 9) arrayOf(car(.6f)) else arrayOf()), grey = if (it < 9) withCar(.6f) else empty).size } })
    }

    private fun shifted(g: FloatArray, dx: Int) = FloatArray(g.size) { i -> g[i / GREY_W * GREY_W + (i % GREY_W + dx).coerceIn(0, GREY_W - 1)] }

    @Test fun `a turned camera is noticed, darkness, noise and a vehicle are not`() {
        fun run(after: (Int) -> FloatArray): Int {
            val m = ViewMonitor()
            for (t in 0..60) assertFalse(m.update(noisy(empty, t), 1000.0 + t))
            return (61..200).count { m.update(after(it), 1000.0 + it) }
        }
        assertEquals(0, run { noisy(empty, it, gain = .4f) })
        assertEquals(0, run { noisy(withCar(.3f), it) })
        assertEquals(0, run { if (it < 70) scene(9) else noisy(empty, it) })
        assertEquals(1, run { noisy(scene(9), it) })
        assertEquals(1, run { noisy(shifted(empty, 40), it) })
    }

    /**
     * WATCHDOG_CLIP_TEST=folder,folder: each with pictures 00001.jpg.. one second apart, zones.txt; models in WATCHDOG_MODELS.
     * Prints each alert, for looking at real recordings.
     */
    @Test fun `real clip`() {
        for (f in System.getenv("WATCHDOG_CLIP_TEST").orEmpty().ifEmpty { return }.split(",")) clip(java.io.File(f))
    }

    private fun clip(dir: java.io.File) {
        println("== ${dir.name}")
        ai.onnxruntime.OrtEnvironment.getEnvironment().let { env ->
            val models = java.io.File(System.getenv("WATCHDOG_MODELS"))
            val model = SecurityDetector(env, java.io.File(models, "scout.onnx").readBytes(), java.io.File(models, "judge.onnx").readBytes())
            val zones = java.io.File(dir, "zones.txt").readLines().filter { it.isNotBlank() }.map { l ->
                val (name, watch, secs, pts) = l.split("|")
                Zone(name, name, Watch.valueOf(watch), pts.split(" ").filter { it.isNotBlank() }.map { p -> p.split(",").let { Point(it[0].toFloat(), it[1].toFloat()) } }, seconds = secs.toDouble())
            }
            val w = ZoneWatcher(zones) { ist }
            val view = ViewMonitor()
            assertNotNull(dir.listFiles { f -> f.extension == "jpg" }).sortedBy { it.name }.forEachIndexed { i, f ->
                val img = javax.imageio.ImageIO.read(f)
                val px = ByteArray(img.width * img.height * 4)
                for (y in 0 until img.height) for (x in 0 until img.width) {
                    val v = img.getRGB(x, y); val o = (y * img.width + x) * 4
                    px[o] = (v shr 16).toByte(); px[o + 1] = (v shr 8).toByte(); px[o + 2] = v.toByte()
                }
                val rgba = RgbaImage(img.width, img.height, px)
                val grey = smallGrey(rgba)
                val t = night + i
                if (view.update(grey, t)) println("$i s: view changed")
                if (i == 0) println("first picture: " + model.judge(rgba).sortedByDescending { it.confidence }.take(3) + " scout " + model.look(rgba).sortedByDescending { it.confidence }.take(3))
                val found = model.detect(rgba, dir.name, t, ZoneWatcher.VEHICLE in w.wanted(t))
                for (a in w.update(found, img.width, img.height, grey, t, !view.turned)) println("$i s: ${a.text} (${(a.detection.confidence * 100).toInt()}% ${a.detection.x1.toInt()},${a.detection.y1.toInt()})")
            }
            println("second looks: ${model.secondLooks} of ${model.looks}")
        }
    }
}
