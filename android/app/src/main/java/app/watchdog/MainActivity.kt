package app.watchdog

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS
import android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS
import android.text.InputType
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import app.watchdog.core.Login
import app.watchdog.core.RtspUrl
import app.watchdog.core.SendState
import app.watchdog.core.Uplink
import java.io.File
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

class MainActivity : Activity() {
    private lateinit var ui: Ui
    private lateinit var settings: Settings
    private lateinit var content: FrameLayout
    private lateinit var tabs: List<TextView>
    private val clock = Handler(Looper.getMainLooper())
    private var refresh: () -> Unit = {}
    private var tab = 0

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        ui = Ui(this)
        settings = Settings(this)
        content = FrameLayout(this)
        tabs = listOf("Watch", "Alerts", "Setup").mapIndexed { i, name ->
            ui.text(name, 16f, bold = true).apply {
                gravity = android.view.Gravity.CENTER
                minHeight = ui.dp(52)
                isClickable = true
                isFocusable = true
                setOnClickListener { show(i) }
            }
        }
        val root = ui.column()
        root.addView(ui.row(*tabs.toTypedArray()))
        root.addView(content, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        root.setOnApplyWindowInsetsListener { v, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val b = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                v.setPadding(b.left, b.top, b.right, b.bottom)
                WindowInsets.CONSUMED
            } else {
                v.onApplyWindowInsets(insets)
            }
        }
        if (Build.VERSION.SDK_INT < 30) root.fitsSystemWindows = true
        setContentView(root)
        show(saved?.getInt("tab") ?: if (settings.missing() == null) 0 else 2)
    }

    override fun onSaveInstanceState(out: Bundle) {
        super.onSaveInstanceState(out)
        out.putInt("tab", tab)
    }

    override fun onResume() {
        super.onResume()
        Status.screenOpen = true
        if (settings.on) GuardService.start(this) // also brings the phone's own camera back after a restart
        tick()
    }

    override fun onPause() {
        Status.screenOpen = false
        clock.removeCallbacksAndMessages(null)
        super.onPause()
    }

    private fun tick() {
        refresh()
        clock.removeCallbacksAndMessages(null)
        clock.postDelayed(::tick, 1000)
    }

    private fun show(i: Int) {
        tab = i
        tabs.forEachIndexed { n, t ->
            t.setTextColor(ui.color(if (n == i) R.color.accent else R.color.soft))
            t.isSelected = n == i
        }
        refresh = {}
        content.removeAllViews()
        val page = when (i) { 0 -> watchPage(); 1 -> alertsPage(); else -> setupPage() }
        content.addView(ScrollView(this).apply { addView(page); isFillViewport = true })
        refresh()
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    // ---- Watch ------------------------------------------------------------------

    private fun watchPage(): View {
        val title = ui.text("", 24f, bold = true)
        val detail = ui.note("")
        val button = ui.button("", main = true) { toggle() }
        val cameras = ui.column()
        val phone = ui.text("")
        val speed = ui.text("")
        val server = ui.text("")
        val fixes = ui.column()
        val test = ui.note("Checks detection on a stored tiger photo, and how fast this phone is. Photo: にほ on Flickr, CC BY 2.0.")
        lateinit var testButton: View
        testButton = ui.button("Test this phone") { selfTest(test, testButton) }
        val loadNote = ui.note("Opens your cameras again and again until there are 10, as hard as this phone can work. No alerts are raised.")
        val loadButton = ui.button("") { toggleLoadTest() }
        var shown: List<String>? = null
        var fixesShown: List<String>? = null

        refresh = {
            val list = Status.cameras.takeIf { Status.running }.orEmpty()
            val live = list.count { it.state == CameraState.LIVE }
            val names = when {
                settings.missing() != null -> emptyList()
                settings.loadTest -> list.map { it.name }
                else -> settings.cameraNames()
            }
            val off = if (settings.loadTest) 0 else names.count { settings.isOff(it) }
            title.text = when {
                settings.on && settings.loadTest -> "Test with $live of ${list.size} cameras"
                !settings.on -> "Not watching"
                names.isNotEmpty() && off == names.size -> "Every camera is off"
                !Status.running -> "Starting"
                live == list.size -> if (live == 1) "Watching 1 camera" else "Watching $live cameras"
                else -> "Watching $live of ${list.size} cameras"
            }
            title.setTextColor(ui.color(if (settings.on && (off == 0 || off < names.size) && (!Status.running || live == list.size)) R.color.good else R.color.bad))
            detail.text = if (settings.loadTest) "No alerts are raised during this test. Let it run 15 minutes, then send a screenshot of this page." else settings.missing()?.let { "$it Open Setup." }
                ?: listOfNotNull("animals".takeIf { settings.animals }, "people".takeIf { settings.people })
                    .joinToString(" and ", "Looking for ", " at ${settings.siteName}") +
                    if (off == 0) "" else if (off == 1) ". 1 camera is turned off" else ". $off cameras are turned off"
            button.text = if (settings.on) "Stop watching" else "Start watching"
            loadButton.text = if (settings.loadTest) "End the 10-camera test" else "Start the 10-camera test"
            loadButton.shown(!settings.phoneCamera)
            loadNote.shown(!settings.phoneCamera)

            if (shown != names) {
                shown = names
                cameras.removeAllViews()
                names.forEach { cameras.addView(cameraCard(it)) }
            }
            for (n in 0 until cameras.childCount) (cameras.getChildAt(n).tag as () -> Unit)()

            val s = phoneStatus(this)
            phone.text = "Battery ${s.percent}%, ${if (s.plugged) "charging" else "not on the charger"}, ${s.temperature.toInt()} °C" +
                if (picturesPerSecond(s) < 3) ". Warm, so checking fewer pictures." else ""
            phone.setTextColor(ui.color(if (s.plugged && s.temperature < 44) R.color.ink else R.color.bad))
            val pace = list.map { it.checkSeconds }.filter { it > 0 }
            speed.text = "Each check takes ${Status.detectMs.toInt()} ms. WatchDog uses ${Status.memoryMb} MB of memory." +
                if (pace.isEmpty()) "" else " Slowest camera is checked every %.1f seconds.".format(pace.max())
            speed.shown(Status.detectMs > 0)
            val waiting = if (Status.waiting > 0) " ${Status.waiting} messages waiting." else ""
            server.text = when {
                settings.server() == null -> "No alert server set up. Alerts stay on this phone."
                !Status.running -> "Alert server: checked when watching starts."
                else -> "Alert server: " + when (Status.server) {
                    SendState.OK -> "connected."
                    SendState.WAITING -> "connecting."
                    SendState.UNREACHABLE -> "not reachable, trying again."
                    SendState.KEY_REFUSED -> "refused the site key. Check it in Setup."
                    SendState.SERVER_ERROR -> "has a problem, trying again."
                    SendState.NOT_SET_UP -> "not set up."
                } + waiting
            }
            val todo = phoneFixes()
            if (fixesShown != todo.map { it.first }) {
                fixesShown = todo.map { it.first }
                fixes.removeAllViews()
                todo.forEach { (text, label, action) -> fixes.addView(ui.card(ui.text(text), ui.button(label) { action() })) }
            }
        }
        return ui.column(
            ui.card(title, detail, button), fixes, cameras,
            ui.card(ui.heading("This phone"), phone, speed, server),
            ui.card(ui.heading("Test"), test, testButton, loadNote, loadButton),
            pad = 16,
        )
    }

    private fun cameraCard(name: String): View {
        val picture = ImageView(this).apply { adjustViewBounds = true; contentDescription = "Newest picture from $name" }
        val state = ui.note("")
        val top = if (settings.loadTest) ui.heading(name) else ui.switch(name, !settings.isOff(name)) { on ->
            settings.setOff(name, !on)
            if (settings.on) GuardService.start(this, reload = true)
            refresh()
        }
        return ui.card(top, state, picture).apply {
            tag = tag@{
                val c = Status.cameras.find { it.name == name }.takeIf { Status.running }
                val off = !settings.loadTest && settings.isOff(name)
                picture.shown(c != null && !off)
                if (off || c == null) {
                    state.text = if (off) "Off. This camera is not being watched" else "Not watching"
                    state.setTextColor(ui.color(if (off) R.color.bad else R.color.soft))
                    return@tag
                }
                val pace = if (c.state == CameraState.LIVE && c.checkSeconds > 0) ", checked every %.1f seconds".format(c.checkSeconds) else ""
                state.text = c.state.label + pace + if (c.behind && c.state == CameraState.LIVE) ". Falling behind: use fewer cameras on this phone" else ""
                state.setTextColor(ui.color(if (!c.behind && c.state == CameraState.LIVE || c.state == CameraState.CONNECTING) R.color.soft else R.color.bad))
                c.preview?.let { picture.setImageBitmap(it) }
            }
        }
    }

    /** What still stands between this phone and a whole night of watching. */
    @SuppressLint("BatteryLife") // this app is exactly the case the exemption is for: a dedicated safety phone
    private fun phoneFixes(): List<Triple<String, String, () -> Unit>> = buildList {
        if (!getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)) {
            add(Triple("Android may stop WatchDog at night to save battery.", "Let WatchDog run all night") {
                startActivity(Intent(ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            })
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            add(Triple("Notifications are off, so alerts do not show on this phone.", "Allow notifications") {
                ask(Manifest.permission.POST_NOTIFICATIONS)
            })
        }
        if (settings.phoneCamera && checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            add(Triple("WatchDog may not use this phone's camera yet.", "Allow the camera") { ask(Manifest.permission.CAMERA) })
        }
    }

    /** Android asks only twice. After that, only its settings page helps. */
    private fun ask(permission: String) {
        val p = getSharedPreferences("asked", MODE_PRIVATE)
        if (p.getBoolean(permission, false) && !shouldShowRequestPermissionRationale(permission)) return appSettings()
        p.edit().putBoolean(permission, true).apply()
        requestPermissions(arrayOf(permission), 1)
    }

    private fun appSettings() = startActivity(Intent(ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))

    override fun onRequestPermissionsResult(code: Int, permissions: Array<String>, results: IntArray) {
        if (settings.on && Manifest.permission.CAMERA in permissions) GuardService.start(this, reload = true)
        refresh()
    }

    private fun toggleLoadTest() {
        settings.missing()?.let { toast(it); return show(2) }
        settings.loadTest = !settings.loadTest
        settings.on = settings.loadTest
        if (settings.on) GuardService.start(this, reload = true) else GuardService.stop(this)
        refresh()
    }

    private fun toggle() {
        if (settings.on) {
            settings.loadTest = false
            settings.on = false
            GuardService.stop(this)
        } else {
            settings.missing()?.let { toast(it); return show(2) }
            if (settings.phoneCamera && checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                return ask(Manifest.permission.CAMERA)
            }
            settings.on = true
            GuardService.start(this)
        }
        refresh()
    }

    private fun selfTest(out: TextView, button: View) {
        button.isEnabled = false
        out.text = "Testing. This takes a few seconds."
        thread {
            val result = try {
                val image = assets.open("test-tiger.jpg").use { BitmapFactory.decodeStream(it) }.toImage()
                loadDetector(this, animals = true, people = settings.people).use { d ->
                    var found = d.detect(image)
                    val start = System.nanoTime()
                    repeat(5) { found = d.detect(image) }
                    val ms = (System.nanoTime() - start) / 5_000_000
                    val best = found.filter { it.species == "tiger" }.maxOfOrNull { it.confidence } ?: 0f
                    // The worst case, with movement on every camera. Quiet cameras hardly use the detector.
                    val n = maxOf(1, settings.cameraCount())
                    val speed = "With movement on ${if (n == 1) "the camera" else "all $n cameras"} at once, each is checked every %.1f seconds."
                        .format(maxOf(1 / 3.0, n * (ms + 15) / 1000.0))
                    if (best >= 0.45f) "Passed. Tiger found, ${(best * 100).toInt()}% sure, $ms ms per check. $speed"
                    else "Failed: the tiger was not found ($ms ms per check). Please send a screenshot of this."
                }
            } catch (e: Exception) {
                "Failed: ${e.javaClass.simpleName} ${e.message.orEmpty().take(120)}"
            }
            runOnUiThread { out.text = result; button.isEnabled = true }
        }
    }

    // ---- Alerts --------------------------------------------------------------------

    private fun alertsPage(): View {
        val list = ui.column(pad = 16)
        var shownId = -1L
        refresh = {
            if (shownId != Status.lastAlert) {
                shownId = Status.lastAlert
                list.removeAllViews()
                val alerts = AlertLog(this).latest(30)
                if (alerts.isEmpty()) list.addView(ui.card(ui.heading("No alerts yet"), ui.note("Every alert is kept here with its photo.")))
                for (a in alerts) {
                    val photo = ImageView(this).apply {
                        adjustViewBounds = true
                        contentDescription = "Photo of the alert"
                        setImageBitmap(BitmapFactory.decodeFile(a.photo.path, BitmapFactory.Options().apply { inSampleSize = 2 }))
                    }
                    val time = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.MEDIUM).format(Date((a.time * 1000).toLong()))
                    list.addView(ui.card(ui.heading("${label(a.species)}, ${(a.confidence * 100).toInt()}% sure"), ui.note("${a.camera}, $time"), photo))
                }
            }
        }
        return list
    }

    // ---- Setup ------------------------------------------------------------------------

    private fun setupPage(): View {
        val s = settings
        val number = InputType.TYPE_CLASS_NUMBER
        val address = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        val secret = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD

        val site = ui.field(s.siteName)
        val animals = ui.check("Tigers, leopards and bears", s.animals)
        val from = ui.field(clockText(s.peopleFrom), "22:00", InputType.TYPE_CLASS_DATETIME or InputType.TYPE_DATETIME_VARIATION_TIME)
        val until = ui.field(clockText(s.peopleUntil), "06:00", InputType.TYPE_CLASS_DATETIME or InputType.TYPE_DATETIME_VARIATION_TIME)
        val seconds = ui.field(s.peopleSeconds.toString(), type = number)
        val hours = ui.column(
            ui.row(ui.labelled("From (24-hour time)", from), ui.labelled("Until", until)),
            ui.labelled("Alert after they stay this many seconds", seconds),
            ui.note("The same time in both boxes means day and night."),
        ).apply { shown(s.people) }
        val people = ui.check("People", s.people) { hours.shown(it) }

        val brands = RadioGroup(this)
        val brandIds = RtspUrl.Brand.entries.map { View.generateViewId() }
        RtspUrl.Brand.entries.forEach { b -> brands.addView(RadioButton(this).apply { text = b.label; id = brandIds[b.ordinal]; textSize = 16f; minHeight = ui.dp(44) }) }
        brands.check(brandIds[s.brand.ordinal])
        val host = ui.field(s.host, "192.168.0.11", address)
        val user = ui.field(s.user)
        val savedPassword = s.password
        val password = ui.field("", if (savedPassword.isEmpty()) "" else "Saved. Type to change it", secret)
        val channels = ui.field(s.channels, "2, 3", InputType.TYPE_CLASS_TEXT)
        val sharp = ui.check("Use the sharp picture for 1 or 2 cameras (finds animals farther away)", s.sharp)
        val result = ui.note("")
        val recorder = ui.column(
            ui.note("Make of the recorder or camera"), brands, ui.labelled("Address (several IP cameras: put a comma between)", host), ui.labelled("User name", user), ui.labelled("Password", password),
            ui.labelled("Camera numbers, up to 10 cameras in all", channels), sharp,
        ).apply { shown(!s.phoneCamera) }
        val fromRecorder = View.generateViewId()
        val fromPhone = View.generateViewId()
        val source = RadioGroup(this).apply {
            addView(RadioButton(context).apply { text = "CCTV recorder or IP camera"; id = fromRecorder; textSize = 16f; minHeight = ui.dp(44) })
            addView(RadioButton(context).apply { text = "This phone's own camera"; id = fromPhone; textSize = 16f; minHeight = ui.dp(44) })
            check(if (s.phoneCamera) fromPhone else fromRecorder)
        }

        val url = ui.field(s.serverUrl, "https://", address)
        val siteId = ui.field(s.siteId, "moharli-1")
        val savedKey = s.siteKey
        val key = ui.field("", if (savedKey.isEmpty()) "" else "Saved. Type to change it", secret)
        val alarm = ui.check("Also sound an alarm on this phone", s.alarmHere)
        val serverResult = ui.note("")

        /** Saves every field. False if something is wrong, after saying what. */
        fun save(): Boolean {
            val f = parseClock(from.string())
            val u = parseClock(until.string())
            if (people.isChecked && (f == null || u == null)) { toast("Write the time like 22:00"); return false }
            s.siteName = site.string().ifEmpty { "My site" }
            s.animals = animals.isChecked
            s.people = people.isChecked
            if (f != null && u != null) { s.peopleFrom = f; s.peopleUntil = u }
            s.peopleSeconds = seconds.string().toIntOrNull()?.coerceIn(0, 600) ?: 0
            s.phoneCamera = source.checkedRadioButtonId == fromPhone
            s.brand = RtspUrl.Brand.entries[brandIds.indexOf(brands.checkedRadioButtonId)]
            s.host = host.string().removePrefix("rtsp://").trimEnd('/')
            s.user = user.string()
            if (password.text.isNotEmpty()) s.password = password.text.toString()
            s.channels = channels.string()
            s.sharp = sharp.isChecked
            s.alarmHere = alarm.isChecked
            s.serverUrl = url.string()
            s.siteId = siteId.string()
            if (key.text.isNotEmpty()) s.siteKey = key.string()
            s.missing()?.let { toast(it); return false }
            return true
        }

        val testCameras = ui.button("Test the cameras") {
            if (!save()) return@button
            result.text = "Testing"
            thread {
                val text = s.cameras().filter { it.url != null }.joinToString("\n") { c ->
                    "${c.name}: " + when (s.loginGuard().check(c.url!!)) {
                        Login.OK -> "found, password accepted."
                        Login.REFUSED -> "password refused. It is not tried again until you change it."
                        Login.UNREACHABLE -> "no answer. Is this phone on the same Wi-Fi as the recorder?"
                        Login.NO_CAMERA -> "no camera with this number."
                        Login.UNKNOWN -> "answered, but not as expected."
                    }
                }
                runOnUiThread { result.text = text }
            }
        }
        val again = ui.button("The password is right, try it once more") {
            s.loginGuard().forget()
            result.text = "Ready. Press \"Test the cameras\" for one more try."
        }
        recorder.addView(testCameras)
        recorder.addView(again)
        recorder.addView(result)
        source.setOnCheckedChangeListener { _, id -> recorder.shown(id == fromRecorder) }

        val testServer = ui.button("Test the server") {
            if (!save()) return@button
            if (s.server() == null) { serverResult.text = "Enter the server address first."; return@button }
            serverResult.text = "Testing. A sleeping server can take half a minute."
            thread {
                // A heartbeat only: it proves the address and key, and nobody gets a call.
                val up = Uplink(File(cacheDir, "server-test"), s::server, BuildConfig.VERSION_NAME)
                up.heartbeat(s.cameras().associate { it.name to true }, now())
                val text = when (up.state) {
                    SendState.OK -> "Connected. The server accepted this site."
                    SendState.KEY_REFUSED -> "The server refused the site key or site ID."
                    SendState.UNREACHABLE -> "No answer from the server."
                    else -> "The server answered with an error."
                }
                runOnUiThread { serverResult.text = text }
            }
        }
        val saveButton = ui.button("Save", main = true) {
            if (!save()) return@button
            if (s.on) GuardService.start(this, reload = true)
            toast("Saved")
            show(0)
        }
        return ui.column(
            ui.card(ui.heading("Site"), ui.labelled("Name", site)),
            ui.card(ui.heading("Watch for"), animals, people, hours),
            ui.card(ui.heading("Cameras"), source, recorder),
            ui.card(
                ui.heading("Alert server"), ui.note("It calls and messages people. Leave the address empty to keep alerts on this phone."),
                ui.labelled("Address", url), ui.labelled("Site ID (only for the Azure hub)", siteId), ui.labelled("Site key", key),
                testServer, serverResult, alarm,
            ),
            ui.card(
                ui.heading("Phone maker's battery settings"),
                ui.note("On Xiaomi, Redmi, Oppo, Realme, Vivo and Samsung phones, also open the app settings, allow Autostart, and set Battery to Unrestricted."),
                ui.button("Open app settings") { appSettings() },
            ),
            saveButton, pad = 16,
        )
    }

    private fun EditText.string() = text.toString().trim()
    private fun clockText(m: Int) = "%02d:%02d".format(m / 60, m % 60)
    private fun parseClock(s: String): Int? {
        val m = Regex("""(\d{1,2})[:.](\d{2})""").matchEntire(s) ?: return null
        val (h, min) = m.destructured.let { (a, b) -> a.toInt() to b.toInt() }
        return if (h < 24 && min < 60) h * 60 + min else null
    }
}
