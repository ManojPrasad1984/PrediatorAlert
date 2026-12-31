package app.watchdog

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import app.watchdog.core.Detection
import app.watchdog.core.RgbaImage
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

fun label(species: String) = species.replace('_', ' ').replaceFirstChar { it.uppercase() }

fun RgbaImage.toBitmap(maxWidth: Int): Bitmap {
    val full = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
    full.copyPixelsFromBuffer(ByteBuffer.wrap(data, 0, width * height * 4))
    if (width <= maxWidth) return full
    return Bitmap.createScaledBitmap(full, maxWidth, height * maxWidth / width, true).also { if (it !== full) full.recycle() }
}

fun Bitmap.toImage(): RgbaImage {
    val b = ByteBuffer.allocate(width * height * 4)
    (if (config == Bitmap.Config.ARGB_8888) this else copy(Bitmap.Config.ARGB_8888, false)).copyPixelsToBuffer(b)
    return RgbaImage(width, height, b.array())
}

fun RgbaImage.toJpeg(maxWidth: Int, mark: Detection? = null): ByteArray {
    val bitmap = toBitmap(maxWidth)
    if (mark != null) {
        val s = bitmap.width.toFloat() / width
        val line = maxOf(2f, bitmap.width / 320f)
        val c = Canvas(bitmap)
        val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.RED; style = Paint.Style.STROKE; strokeWidth = line }
        c.drawRect(mark.x1 * s, mark.y1 * s, mark.x2 * s, mark.y2 * s, p)
        val text = "${label(mark.species)} ${(mark.confidence * 100).toInt()}%"
        p.apply { style = Paint.Style.FILL; textSize = bitmap.width / 36f }
        val top = (mark.y1 * s - p.textSize * 1.4f).coerceAtLeast(0f)
        val left = (mark.x1 * s).coerceIn(0f, maxOf(0f, bitmap.width - p.measureText(text) - 12))
        c.drawRect(left, top, left + p.measureText(text) + 12, top + p.textSize * 1.4f, p)
        c.drawText(text, left + 6, top + p.textSize * 1.05f, p.apply { color = Color.WHITE })
    }
    try {
        for (quality in listOf(82, 65)) {
            val out = ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, quality, it) }.toByteArray()
            if (out.size < 200_000) return out // the free database keeps these
        }
        return ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, 45, it) }.toByteArray()
    } finally {
        bitmap.recycle()
    }
}
