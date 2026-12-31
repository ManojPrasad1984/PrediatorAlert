package app.watchdog.core

/** Width and height of a video from its parameter sets, or null. Decoders want to know before they start. */
fun pictureSize(codec: Codec, sets: List<ByteArray>): Pair<Int, Int>? = try {
    val sps = sets.first { Depacketizer.nalType(codec, it[4]) == if (codec == Codec.H264) 7 else 33 }
    val b = Bits(sps.copyOfRange(if (codec == Codec.H264) 5 else 6, sps.size))
    (if (codec == Codec.H264) h264Size(b) else h265Size(b)).takeIf { it.first in 16..8192 && it.second in 16..8192 }
} catch (_: RuntimeException) {
    null
}

private class Bits(raw: ByteArray) {
    /** Without the 3 that encoders put after two zeros. */
    private val d = raw.filterIndexed { i, v -> !(v.toInt() == 3 && i >= 2 && raw[i - 1].toInt() == 0 && raw[i - 2].toInt() == 0) }
    private var at = 0
    fun bit() = ((d[at shr 3].toInt() shr (7 - (at and 7))) and 1).also { at++ }
    fun bits(n: Int): Int { var v = 0; repeat(n) { v = (v shl 1) or bit() }; return v }
    fun skip(n: Int) { at += n }
    fun ue(): Int { var z = 0; while (bit() == 0) z++; return (1 shl z) - 1 + bits(z) }
    fun se() = ue().let { if (it % 2 == 0) -it / 2 else (it + 1) / 2 }
}

private fun h264Size(b: Bits): Pair<Int, Int> {
    val profile = b.bits(8)
    b.skip(16)
    b.ue()
    var chroma = 1
    if (profile in setOf(100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135)) {
        chroma = b.ue()
        if (chroma == 3) b.bit()
        b.ue(); b.ue(); b.bit()
        if (b.bit() == 1) for (i in 0 until if (chroma == 3) 12 else 8) if (b.bit() == 1) {
            var last = 8
            var next = 8
            repeat(if (i < 6) 16 else 64) {
                if (next != 0) next = (last + b.se() + 256) % 256
                if (next != 0) last = next
            }
        }
    }
    b.ue()
    when (b.ue()) {
        0 -> b.ue()
        1 -> { b.bit(); b.se(); b.se(); repeat(b.ue()) { b.se() } }
    }
    b.ue(); b.bit()
    val w = (b.ue() + 1) * 16
    val rows = b.ue() + 1
    val whole = b.bit()
    val h = rows * 16 * (2 - whole)
    if (whole == 0) b.bit()
    b.bit()
    if (b.bit() == 0) return w to h
    val x = if (chroma == 1 || chroma == 2) 2 else 1
    val y = (if (chroma == 1) 2 else 1) * (2 - whole)
    val crop = List(4) { b.ue() }
    return w - (crop[0] + crop[1]) * x to h - (crop[2] + crop[3]) * y
}

private fun h265Size(b: Bits): Pair<Int, Int> {
    b.skip(4)
    val layers = b.bits(3)
    b.skip(1 + 88 + 8)
    val present = List(layers) { b.bit() to b.bit() }
    if (layers > 0) b.skip(2 * (8 - layers))
    for ((profile, level) in present) b.skip(profile * 88 + level * 8)
    b.ue()
    val chroma = b.ue()
    if (chroma == 3) b.bit()
    val w = b.ue()
    val h = b.ue()
    if (b.bit() == 0) return w to h
    val crop = List(4) { b.ue() }
    return w - (crop[0] + crop[1]) * (if (chroma == 1 || chroma == 2) 2 else 1) to h - (crop[2] + crop[3]) * (if (chroma == 1) 2 else 1)
}
