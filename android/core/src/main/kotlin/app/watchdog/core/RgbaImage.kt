package app.watchdog.core

/** One camera picture: 4 bytes per pixel (red, green, blue, unused), no padding between rows. */
class RgbaImage(val width: Int, val height: Int, val data: ByteArray) {
    init {
        require(width > 0 && height > 0 && data.size >= width * height * 4) { "Bad picture size" }
    }
}

/** Shrinks a picture to a small grey one, averaging blocks so noise does not look like movement. */
fun smallGrey(img: RgbaImage, w: Int = GREY_W, h: Int = GREY_H): FloatArray {
    val out = FloatArray(w * h)
    for (y in 0 until h) {
        val y0 = y * img.height / h
        val y1 = maxOf(y0 + 1, (y + 1) * img.height / h)
        val stepY = maxOf(1, (y1 - y0) / 3)
        for (x in 0 until w) {
            val x0 = x * img.width / w
            val x1 = maxOf(x0 + 1, (x + 1) * img.width / w)
            val stepX = maxOf(1, (x1 - x0) / 3)
            var sum = 0
            var n = 0
            for (sy in y0 until y1 step stepY) for (sx in x0 until x1 step stepX) {
                val i = (sy * img.width + sx) * 4
                sum += 299 * (img.data[i].toInt() and 255) +
                    587 * (img.data[i + 1].toInt() and 255) +
                    114 * (img.data[i + 2].toInt() and 255)
                n++
            }
            out[y * w + x] = sum / (1000f * n)
        }
    }
    return out
}

const val GREY_W = 320
const val GREY_H = 180
