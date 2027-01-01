package app.watchdog

import android.content.Context
import app.watchdog.core.Alert
import org.json.JSONObject
import java.io.File

data class SavedAlert(val id: Long, val camera: String, val species: String, val confidence: Double, val time: Double, val photo: File, val text: String)

/** Alerts kept on the phone, so nothing depends on the server. */
class AlertLog(context: Context) {
    private val dir = File(storage(context).filesDir, "alerts").apply { mkdirs() }

    fun save(id: Long, a: Alert, photo: ByteArray, text: String) {
        File(dir, "$id.jpg").writeBytes(photo)
        File(dir, "$id.json").writeText(
            JSONObject().put("camera", a.camera).put("species", a.species)
                .put("confidence", a.confidence.toDouble()).put("time", a.time).put("text", text).toString(),
        )
        records().drop(KEEP).forEach { it.delete(); File(dir, it.nameWithoutExtension + ".jpg").delete() }
    }

    private fun records() = dir.listFiles { f -> f.extension == "json" }.orEmpty()
        .sortedByDescending { it.nameWithoutExtension.toLongOrNull() ?: 0 }

    fun latest(n: Int): List<SavedAlert> = records().take(n).mapNotNull { f ->
        try {
            val o = JSONObject(f.readText())
            SavedAlert(
                f.nameWithoutExtension.toLong(), o.getString("camera"), o.getString("species"),
                o.getDouble("confidence"), o.getDouble("time"), File(dir, f.nameWithoutExtension + ".jpg"), o.optString("text"),
            )
        } catch (_: Exception) {
            null
        }
    }

    private companion object { const val KEEP = 300 }
}
