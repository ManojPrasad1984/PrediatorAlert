package app.watchdog.core

import java.io.File
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

/**
 * What went wrong and how fast the phone is, for making the app better. It goes along with the heartbeat.
 * Never in it: pictures, passwords, keys, addresses, names of cameras, or the message of an error.
 */
class Diary(private val file: File) {
    private val entries: MutableList<JSONObject> = try {
        if (file.exists()) JSONArray(file.readText()).objects().toMutableList() else mutableListOf()
    } catch (_: Exception) {
        mutableListOf() // cut off by a power cut
    }
    private var onTheWay: Set<String> = emptySet()

    @Synchronized fun add(time: Double, kind: String, text: String, numbers: Map<String, Number> = emptyMap()) {
        val short = text.take(MAX_TEXT)
        val same = entries.find { numbers.isEmpty() && it.getString("kind") == kind && it.getString("text") == short && it.getString("id") !in onTheWay }
        if (same != null) same.put("n", same.getInt("n") + 1)
        else entries += JSONObject().put("id", UUID.randomUUID().toString()).put("ts", time).put("kind", kind).put("text", short).put("n", 1)
            .apply { if (numbers.isNotEmpty()) put("data", JSONObject(numbers)) }
        while (entries.size > MAX) entries.removeAt(0)
        save()
    }

    /** The error and its place in our code. Its message stays here, because it can hold an address. */
    fun error(time: Double, kind: String, e: Throwable) {
        val place = e.stackTrace.firstOrNull { it.className.startsWith("app.watchdog") } ?: e.stackTrace.firstOrNull()
        add(time, kind, "${e.javaClass.simpleName} at ${place?.fileName}:${place?.lineNumber}")
    }

    @Synchronized fun batch(): JSONArray {
        val some = entries.take(BATCH)
        onTheWay = some.map { it.getString("id") }.toSet()
        return JSONArray(some.map { JSONObject(it.toString()) })
    }

    /** After a try to send the last [batch]. */
    @Synchronized fun sent(ok: Boolean) {
        if (ok && onTheWay.isNotEmpty()) { entries.removeAll { it.getString("id") in onTheWay }; save() }
        onTheWay = emptySet()
    }

    @Synchronized fun clear() { entries.clear(); file.delete() }

    private fun save() = try {
        val part = File(file.path + ".part")
        part.writeText(JSONArray(entries).toString())
        part.renameTo(file)
        Unit
    } catch (_: java.io.IOException) { // a full phone must not stop the watching
    }

    private companion object { const val MAX = 500; const val BATCH = 40; const val MAX_TEXT = 300 }
}
