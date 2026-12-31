package app.watchdog

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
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
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.WindowInsets
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import app.watchdog.core.Alert
import app.watchdog.core.Detection
import app.watchdog.core.SendState
import app.watchdog.core.Uplink
import java.io.File
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

/** The frame, and the Watch and Alerts pages. The pages for setting up are in SetupPages.kt. */
class MainActivity : Activity() {
    lateinit var ui: Ui; private set
    lateinit var settings: Settings; private set
    private lateinit var content: FrameLayout
    private lateinit var tabs: List<TextView>
    private lateinit var bar: View
    private lateinit var setup: SetupPages
    private val clock = Handler(Looper.getMainLooper())
    private var refresh: () -> Unit = {}
    private var back: (() -> Unit)? = null
    /** Ends what the page on the screen started, such as the camera. */
    private var leave: () -> Unit = {}
    private var afterPermission: (() -> Unit)? = null
    /** Grows with every page, so slow work can tell that its page is gone. */
    private var visit = 0

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        ui = Ui(this)
        settings = Settings(this)
        setup = SetupPages(this)
        content = FrameLayout(this)
        tabs = listOf("Watch", "Alerts", "Setup").mapIndexed { i, name ->
            ui.text(name, 16f, bold = true).apply {
                gravity = Gravity.CENTER
                minHeight = ui.dp(56)
                isClickable = true
                isFocusable = true
                setOnClickListener { tab(i) }
            }
        }
        bar = ui.row(*tabs.toTypedArray())
        val root = ui.column()
        root.addView(content, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        root.addView(bar)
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
        if (settings.ready) tab(0) else setup.welcome()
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

    override fun onDestroy() {
        visit++
        leave()
        super.onDestroy()
    }

    @Deprecated("The simple way to handle Back without a library")
    override fun onBackPressed() {
        back?.let { it() } ?: finish()
    }

    private fun tick() {
        refresh()
        clock.removeCallbacksAndMessages(null)
        clock.postDelayed(::tick, 1000)
    }

    /** Puts a page on the screen. [back] null: this is a main page. */
    fun page(view: View, back: (() -> Unit)? = null, withTabs: Boolean = false, leave: () -> Unit = {}, refresh: () -> Unit = {}) {
        val old = this.leave
        this.leave = {}
        old()
        visit++
        this.leave = leave
        this.back = back
        this.refresh = refresh
        bar.shown(withTabs)
        currentFocus?.let { getSystemService(android.view.inputmethod.InputMethodManager::class.java).hideSoftInputFromWindow(it.windowToken, 0) }
        content.removeAllViews()
        content.addView(ScrollView(this).apply { addView(view); isFillViewport = true })
        refresh()
    }

    fun tab(i: Int) {
        tabs.forEachIndexed { n, t ->
            t.setTextColor(ui.color(if (n == i) R.color.ink else R.color.soft))
            t.alpha = if (n == i) 1f else 0.8f
            t.isSelected = n == i
        }
        when (i) { 0 -> watchPage(); 1 -> alertsPage(); else -> setup.menu() }
    }

    fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    /** Slow work, with its result on the screen only if the person is still on this page. */
    fun <T> background(work: () -> T, done: (Result<T>) -> Unit) {
        val v = visit
        thread {
            val r = runCatching(work)
            runOnUiThread { if (v == visit) done(r) }
        }
    }

    fun ask(title: String, text: String, yes: String, action: () -> Unit) {
        AlertDialog.Builder(this).setTitle(title).setMessage(text).setPositiveButton(yes) { _, _ -> action() }.setNegativeButton("Cancel", null).show()
    }

    /** After a change in the setup. */
    fun reload() { if (settings.on) GuardService.start(this, reload = true) }

    // ---- Watch ------------------------------------------------------------------

    private fun watchPage() {
        val title = ui.text("", 26f, bold = true)
        val detail = ui.note("")
        val button = ui.button("", main = true) { toggle() }
        val cameras = ui.column()
        val phone = ui.text("")
        val speed = ui.note("")
        val server = ui.text("")
        val linkButton = ui.button("Link this phone") { setup.link() }
        val fixes = ui.column()
        var shown: List<Camera>? = null
        var fixesShown: List<String>? = null

        val refresh = {
            val list = Status.cameras.takeIf { Status.running }.orEmpty()
            val live = list.count { it.state == CameraState.LIVE }
            val names = if (settings.loadTest) list.map { Camera(it.id, it.name, "", 0) } else settings.cameras
            val off = names.count { it.off }
            val missing = settings.missing()
            title.text = when {
                settings.on && settings.loadTest -> "Test with $live of ${list.size} cameras"
                !settings.on -> "Not watching"
                names.isNotEmpty() && off == names.size -> "Every camera is off"
                !Status.running -> "Starting"
                live == list.size -> if (live == 1) "Watching 1 camera" else "Watching $live cameras"
                else -> "Watching $live of ${list.size} cameras"
            }
            title.setTextColor(ui.color(if (settings.on && (names.isEmpty() || off < names.size) && (!Status.running || live == list.size)) R.color.good else R.color.bad))
            detail.text = if (settings.loadTest) "No alerts are raised during this test. Let it run 15 minutes, then take a screenshot of this page."
            else missing ?: listOfNotNull("animals".takeIf { settings.animals }, "people".takeIf { settings.people })
                .joinToString(" and ", "Looking for ", " at ${settings.siteName}") +
                if (off == 0) "" else if (off == 1) ". 1 camera is turned off" else ". $off cameras are turned off"
            button.text = if (settings.on && settings.loadTest) "End the test" else if (settings.on) "Stop watching" else "Start watching"

            if (shown != names) {
                shown = names
                cameras.removeAllViews()
                names.forEach { cameras.addView(cameraCard(it)) }
            }
            @Suppress("UNCHECKED_CAST")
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
            val refused = Status.running && Status.server == SendState.KEY_REFUSED
            server.text = when {
                !settings.linked -> "Not linked to an owner's account. Alerts stay on this phone."
                !Status.running -> "Linked to ${settings.siteName}."
                refused -> "This phone was removed from the owner's account. Link it again."
                else -> when (Status.server) {
                    SendState.OK -> "Linked to ${settings.siteName}. Connected."
                    SendState.UNREACHABLE -> "No internet, or the server is away. Trying again."
                    SendState.SERVER_ERROR -> "The server has a problem. Trying again."
                    else -> "Connecting to the owner's account."
                } + waiting
            }
            server.setTextColor(ui.color(if (settings.linked && !refused) R.color.ink else R.color.bad))
            linkButton.shown(!settings.linked || refused)
            val todo = phoneFixes()
            if (fixesShown != todo.map { it.first }) {
                fixesShown = todo.map { it.first }
                fixes.removeAllViews()
                todo.forEach { (text, label, action) -> fixes.addView(ui.card(ui.text(text), ui.button(label) { action() })) }
            }
        }
        page(
            ui.column(ui.card(title, detail, button), fixes, cameras, ui.card(ui.heading("This phone"), phone, server, speed, linkButton), pad = 16),
            withTabs = true, refresh = refresh,
        )
    }

    private fun cameraCard(camera: Camera): View {
        val name = camera.name
        val picture = ImageView(this).apply { adjustViewBounds = true; contentDescription = "Newest picture from $name" }
        val state = ui.note("")
        val top = if (settings.loadTest) ui.heading(name) else ui.switch(name, !camera.off) { on ->
            settings.cameras.find { it.id == camera.id }?.let { settings.change(it.copy(off = !on)) }
            reload()
            refresh()
        }
        return ui.card(top, state, picture).apply {
            tag = tag@{
                val c = Status.cameras.find { it.id == camera.id }.takeIf { Status.running }
                picture.shown(c?.preview != null && !camera.off)
                if (camera.off || c == null) {
                    state.text = if (camera.off) "Off. This camera is not being watched" else "Not watching"
                    state.setTextColor(ui.color(if (camera.off) R.color.bad else R.color.soft))
                    return@tag
                }
                val live = c.state == CameraState.LIVE
                val muted = camera.id in settings.muted
                val pace = if (live && c.checkSeconds > 0) ", checked every %.1f seconds".format(c.checkSeconds) else ""
                state.text = c.state.label + pace + (if (c.behind && live) ". Falling behind: use fewer cameras on this phone" else "") +
                    if (muted) ". Alerts are off in the owner's app" else ""
                state.setTextColor(ui.color(if (!muted && (!c.behind && live || c.state == CameraState.CONNECTING)) R.color.soft else R.color.bad))
                c.preview?.let { picture.setImageBitmap(it) }
            }
        }
    }

    /** What still stands between this phone and a whole night of watching. */
    @SuppressLint("BatteryLife") // this app is exactly the case the exemption is for: a dedicated safety phone
    fun phoneFixes(): List<Triple<String, String, () -> Unit>> = buildList {
        if (!getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)) {
            add(Triple("Android may stop WatchDog at night to save battery.", "Let WatchDog run all night") {
                startActivity(Intent(ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            })
        }
        if (Build.VERSION.SDK_INT >= 33 && !has(Manifest.permission.POST_NOTIFICATIONS)) {
            add(Triple("Notifications are off, so alerts do not show on this phone.", "Allow notifications") { permission(Manifest.permission.POST_NOTIFICATIONS) {} })
        }
        if (settings.usesPhoneCamera && !has(Manifest.permission.CAMERA)) {
            add(Triple("WatchDog may not use this phone's camera yet.", "Allow the camera") { permission(Manifest.permission.CAMERA) { reload() } })
        }
    }

    private fun has(permission: String) = checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    /** Android asks only twice. After that, only its settings page helps. */
    fun permission(permission: String, then: () -> Unit) {
        if (has(permission)) return then()
        val p = getSharedPreferences("asked", MODE_PRIVATE)
        if (p.getBoolean(permission, false) && !shouldShowRequestPermissionRationale(permission)) {
            toast("Allow it on this page, under Permissions")
            return appSettings()
        }
        p.edit().putBoolean(permission, true).apply()
        afterPermission = then
        requestPermissions(arrayOf(permission), 1)
    }

    fun appSettings() = startActivity(Intent(ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))

    override fun onRequestPermissionsResult(code: Int, permissions: Array<String>, results: IntArray) {
        val then = afterPermission
        afterPermission = null
        if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) then?.invoke()
        refresh()
    }

    fun toggleLoadTest() {
        if (!settings.loadTest && settings.recorders.isEmpty()) return toast("This test needs a recorder or an IP camera.")
        settings.loadTest = !settings.loadTest
        settings.on = settings.loadTest
        if (settings.on) GuardService.start(this, reload = true) else GuardService.stop(this)
        tab(0)
    }

    fun toggle() {
        if (settings.on) {
            settings.loadTest = false
            settings.on = false
            GuardService.stop(this)
            return refresh()
        }
        settings.missing()?.let { toast(it); return if (settings.cameras.isEmpty()) setup.search() else setup.watchFor() }
        val go = { settings.on = true; GuardService.start(this); refresh() }
        if (settings.usesPhoneCamera) permission(Manifest.permission.CAMERA, go) else go()
    }

    // ---- Tests, reached from Setup ---------------------------------------------------

    fun selfTest(done: (String, Boolean) -> Unit) = background({
        val image = assets.open("test-tiger.jpg").use { BitmapFactory.decodeStream(it) }.toImage()
        loadDetector(this, animals = true, people = settings.people).use { d ->
            d.detect(image)
            val start = System.nanoTime()
            var found = emptyList<Detection>()
            repeat(5) { found = d.detect(image) }
            val ms = (System.nanoTime() - start) / 5_000_000
            val best = found.filter { it.species == "tiger" }.maxOfOrNull { it.confidence } ?: 0f
            // The worst case, with movement on every camera. Quiet cameras hardly use the detector.
            val n = maxOf(1, settings.cameras.size)
            val speed = "With movement on ${if (n == 1) "the camera" else "all $n cameras"} at once, each is checked every %.1f seconds."
                .format(maxOf(1 / 3.0, n * (ms + 15) / 1000.0))
            if (best >= 0.45f) "Passed. Tiger found, ${(best * 100).toInt()}% sure, $ms ms per check. $speed" to true
            else "Failed: the tiger was not found ($ms ms per check). Please send a screenshot of this." to false
        }
    }) { r -> r.getOrElse { "Failed: ${it.javaClass.simpleName} ${it.message.orEmpty().take(120)}" to false }.let { (text, good) -> done(text, good) } }

    /** A real message to the owner, marked as a test. */
    fun testAlert(done: (String, Boolean) -> Unit) = background({
        val image = assets.open("test-tiger.jpg").use { BitmapFactory.decodeStream(it) }.toImage()
        val dir = File(cacheDir, "test-alert").apply { deleteRecursively() }
        val up = Uplink(dir, settings::server, BuildConfig.VERSION_NAME, onNews = settings::news)
        val camera = settings.cameras.first()
        up.queueAlert(camera.id, Alert(camera.name, "tiger", "", 0.9f, Detection("tiger", 0.9f, 0f, 0f, 1f, 1f), now()), listOf(image.toJpeg(960)), test = true)
        val sent = up.drain() && up.state == SendState.OK
        dir.deleteRecursively()
        if (sent) "Sent. The owner's app shows it as a test." to true else "Not sent: " + when (up.state) {
            SendState.KEY_REFUSED -> "this phone is no longer linked. Link it again."
            SendState.UNREACHABLE -> "the server does not answer. Check the internet."
            else -> "the server had a problem. Try again in a minute."
        } to false
    }) { r -> r.getOrElse { "Not sent: ${it.javaClass.simpleName}" to false }.let { (text, good) -> done(text, good) } }

    // ---- Alerts --------------------------------------------------------------------

    private fun alertsPage() {
        val list = ui.column(pad = 16)
        var shownId = -1L
        page(list, withTabs = true, refresh = {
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
                    val time = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date((a.time * 1000).toLong()))
                    list.addView(ui.card(ui.heading("${label(a.species)}, ${(a.confidence * 100).toInt()}% sure"), ui.note("${a.camera}, $time"), photo))
                }
            }
        })
    }
}
