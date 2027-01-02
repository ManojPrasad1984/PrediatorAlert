package app.watchdog

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.net.ConnectivityManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS
import android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS
import android.provider.Settings.ACTION_WIFI_SETTINGS
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.WindowInsets
import android.view.inputmethod.InputMethodManager
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import app.watchdog.core.CameraSetting
import app.watchdog.core.Level
import app.watchdog.core.LinkCode
import app.watchdog.core.SendState
import app.watchdog.core.ServerConfig
import app.watchdog.core.link
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

/**
 * The screen of the site phone. It only shows how things are: the owner sets everything in the owner's app.
 * What is left here is what nobody can do from far away: linking, and what Android asks for on the phone itself.
 */
class MainActivity : Activity() {
    private lateinit var ui: Ui
    private lateinit var settings: Settings
    private lateinit var content: FrameLayout
    private lateinit var tabs: List<TextView>
    private lateinit var bar: View
    private val clock = Handler(Looper.getMainLooper())
    private var refresh: () -> Unit = {}
    private var leave: () -> Unit = {}
    private var afterPermission: (() -> Unit)? = null
    private var tab = 0
    private var linkPage = false
    private var offlineSince = 0L
    /** Grows with every page, so slow work can tell that its page is gone. */
    private var visit = 0

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        ui = Ui(this)
        settings = Settings(this)
        // The page also shows over the screen lock, so the phone can have a lock that only the owner knows.
        if (Build.VERSION.SDK_INT >= 27) setShowWhenLocked(true)
        content = FrameLayout(this)
        tabs = listOf("Watch", "Alerts").mapIndexed { i, name ->
            ui.text(name, 16f, bold = true).apply {
                gravity = Gravity.CENTER
                minHeight = ui.dp(56)
                isClickable = true
                isFocusable = true
                setOnClickListener { show(i) }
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
        show(0)
    }

    override fun onResume() {
        super.onResume()
        Status.screenOpen = true
        if (settings.busy) GuardService.start(this) // also brings the phone's own camera back after a restart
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

    /** Never leaves the app for good: the watching goes on behind it. */
    @Deprecated("The simple way to handle Back without a library")
    override fun onBackPressed() {
        if (tab != 0) show(0) else if (!Lock.active(this)) moveTaskToBack(true)
    }

    private fun tick() {
        Lock.update(this, settings)
        if (linkPage != needsLink()) show(0)
        refresh()
        clock.removeCallbacksAndMessages(null)
        clock.postDelayed(::tick, 1000)
    }

    /** As long as the link works there is no way to link the phone to somebody else. */
    private fun needsLink() = !settings.linked || Status.server == SendState.KEY_REFUSED

    private fun show(i: Int) {
        tab = i
        linkPage = needsLink()
        tabs.forEachIndexed { n, t -> t.setTextColor(ui.color(if (n == i) R.color.ink else R.color.soft)); t.isSelected = n == i }
        if (i == 1) alertsPage() else if (linkPage) linkPage() else watchPage()
    }

    private fun page(view: View, leave: () -> Unit = {}, refresh: () -> Unit = {}) {
        val old = this.leave
        this.leave = leave
        old()
        visit++
        this.refresh = refresh
        bar.shown(settings.cameras.isNotEmpty() || settings.linked)
        currentFocus?.let { getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(it.windowToken, 0) }
        content.removeAllViews()
        content.addView(ScrollView(this).apply { addView(view); isFillViewport = true })
        refresh()
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    // ---- Linking ----------------------------------------------------------------------

    private fun linkPage() {
        val camera = ImageView(this).apply { adjustViewBounds = true; contentDescription = "Picture of the camera, to scan the code"; shown(false) }
        var scanner: QrScanner? = null
        val code = ui.field("", "1234 5678", InputType.TYPE_CLASS_PHONE)
        val server = ui.field(BuildConfig.SERVER.ifEmpty { settings.serverUrl }, "https://", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val result = ui.badge("", false).apply { shown(false) }
        var working = false
        fun say(text: String, good: Boolean = false) {
            result.text = text
            result.setTextColor(ui.color(if (good) R.color.good else R.color.bad))
            result.shown(true)
        }
        fun trade(c: LinkCode) {
            if (working) return
            val url = c.server ?: server.text.toString().trim()
            if (url.isEmpty()) return say("Type the server address too, or scan the QR code.")
            ServerConfig.addressProblem(url)?.let { return say(it) }
            working = true
            say("Linking. A sleeping server can take half a minute.", good = true)
            val v = visit
            thread {
                val r = runCatching { link(url, c.code, phoneName(), BuildConfig.VERSION_NAME, settings.phoneKey.publicKey) }
                r.getOrNull()?.let(settings::link) // also if the page is gone: the code is used up
                runOnUiThread {
                    working = false
                    if (r.isSuccess) { Status.server = SendState.WAITING; GuardService.restart(this) }
                    if (v != visit) return@runOnUiThread
                    r.exceptionOrNull()?.let { return@runOnUiThread say(it.message ?: "That did not work.") }
                    toast("Linked to ${settings.siteName}")
                    show(0)
                }
            }
        }
        lateinit var scan: View
        scan = ui.button("Scan the QR code", main = true) {
            permission(Manifest.permission.CAMERA) {
                scan.shown(false)
                camera.shown(true)
                scanner = QrScanner(this, camera, onText = { text ->
                    val c = LinkCode.parse(text)
                    if (c == null) { if (!working) say( // the text itself is never shown or kept: it can hold a sign-in secret
                        if (text.startsWith("otpauth", ignoreCase = true)) "This picture is for your authenticator app. To link this phone, open the owner app and tap Link the site phone."
                        else "This is not a WatchDog code.",
                    ) } else { scanner?.stop(); camera.shown(false); scan.shown(true); trade(c) }
                }, onProblem = { camera.shown(false); scan.shown(true); say("The camera did not start. Type the code instead.") }).also { it.start() }
            }
        }
        val watching = settings.on && settings.cameras.isNotEmpty()
        val refused = settings.linked
        page(
            ui.column(
                ui.text(if (refused) "Link this phone again" else "Link this phone to the owner", 30f, bold = true).apply { setPadding(0, ui.dp(24), 0, ui.dp(12)) },
                ui.badge(settings.ended, false).apply { shown(settings.ended.isNotEmpty()) },
                ui.badge("This phone goes on watching, but the owner gets no alerts from it.", false).apply { shown(watching || refused) },
                ui.card(
                    ui.text("1. Put this phone on its charger and connect it to the same Wi-Fi as the cameras."),
                    ui.text("2. The owner opens the WatchDog owner app, signs in and taps Link the site phone."),
                    ui.text("3. Scan the code that it shows. The owner sets up everything else there."),
                    scan, camera,
                ).apply { (layoutParams as LinearLayout.LayoutParams).topMargin = ui.dp(12) },
                result,
                ui.card(
                    ui.heading("Or type the code"), ui.labelled("Code", code), ui.labelled("Server address", server).apply { shown(BuildConfig.SERVER.isEmpty()) },
                    ui.button("Link") { LinkCode.parse(code.text.toString())?.let(::trade) ?: say("The code has 8 digits.") },
                ),
                ui.note("WatchDog ${BuildConfig.VERSION_NAME}"),
                pad = 16,
            ),
            leave = { scanner?.stop() },
        )
    }

    // ---- How things are ------------------------------------------------------------------

    private fun watchPage() {
        val title = ui.text("", 26f, bold = true)
        val detail = ui.note("")
        val todo = ui.column()
        val problems = ui.column()
        val cameras = ui.column()
        val phone = ui.text("")
        val speed = ui.note("")
        val server = ui.text("")
        var camerasShown: List<CameraSetting>? = null
        var todoShown: String? = null
        var problemsShown: List<Pair<Level, String>>? = null

        val refresh = {
            val test = settings.loadTest
            val list = Status.cameras.takeIf { Status.running }.orEmpty()
            val live = list.count { it.state == CameraState.LIVE }
            val all = settings.cameras
            val off = all.count { !it.on }
            title.text = when {
                test -> "Speed test with $live of ${list.size} cameras"
                all.isEmpty() -> "Waiting for the owner"
                !settings.on -> "The owner has paused watching"
                off == all.size -> "Every camera is off"
                !Status.running -> "Starting"
                live == list.size -> if (live == 1) "Watching 1 camera" else "Watching $live cameras"
                else -> "Watching $live of ${list.size} cameras"
            }
            title.setTextColor(ui.color(if (settings.on && list.isNotEmpty() && live == list.size) R.color.good else if (all.isEmpty() || off == all.size || !settings.on) R.color.ink else R.color.bad))
            detail.text = when {
                test -> "The owner started it. It ends by itself."
                all.isEmpty() -> "This phone is linked to ${settings.siteName}. The owner now chooses the cameras in the owner app. Leave this phone on its charger."
                else -> "${settings.siteName}. Only the owner can change settings, in the owner app."
            }

            val names = if (test) list.map { CameraSetting(it.id, "", 0, it.name) } else all
            if (camerasShown != names) {
                camerasShown = names
                cameras.removeAllViews()
                names.forEach { cameras.addView(cameraCard(it)) }
            }
            @Suppress("UNCHECKED_CAST")
            for (n in 0 until cameras.childCount) (cameras.getChildAt(n).tag as () -> Unit)()

            val s = phoneStatus(this)
            phone.text = "Battery ${s.percent}%, ${if (s.plugged) "charging" else "not on the charger"}, ${s.temperature.toInt()} °C"
            val pace = list.map { it.checkSeconds }.filter { it > 0 }
            speed.text = "Each check takes ${Status.detectMs.toInt()} ms. WatchDog uses ${Status.memoryMb} MB of memory." +
                if (pace.isEmpty()) "" else " Slowest camera is checked every %.1f seconds.".format(pace.max())
            speed.shown(Status.detectMs > 0)
            val fine = Status.server == SendState.OK || Status.server == SendState.WAITING
            server.text = (if (fine) "Connected to the owner app." else "No contact with the owner app. Trying again.") + if (Status.waiting > 0) " ${Status.waiting} messages waiting." else ""
            server.setTextColor(ui.color(if (fine) R.color.ink else R.color.bad))

            val now = Status.problems.filter { !it.key.startsWith("setting:") }.map { it.level to it.text }
            if (problemsShown != now) {
                problemsShown = now
                problems.removeAllViews()
                now.forEach { (_, text) -> problems.addView(ui.badge(text, false).apply { layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { bottomMargin = ui.dp(12) } }) }
            }
            val needs = missing(this, settings)
            val noWifi = noNetwork()
            val key = "$needs ${settings.makerDone} ${Lock.possible(this)} $noWifi"
            if (todoShown != key) {
                todoShown = key
                todo.removeAllViews()
                todoCards(needs, noWifi).forEach(todo::addView)
            }
        }
        page(ui.column(ui.card(title, detail), todo, problems, cameras, ui.card(ui.heading("This phone"), phone, server, speed, ui.note("WatchDog ${BuildConfig.VERSION_NAME}")), pad = 16), refresh = refresh)
    }

    private fun noNetwork(): Boolean {
        val now = android.os.SystemClock.elapsedRealtime()
        if (getSystemService(ConnectivityManager::class.java).activeNetwork != null) { offlineSince = 0; return false }
        if (offlineSince == 0L) offlineSince = now
        return now - offlineSince > 30_000
    }

    private fun cameraCard(camera: CameraSetting): View {
        val picture = ImageView(this).apply { adjustViewBounds = true; contentDescription = "Newest picture from ${camera.name}" }
        val state = ui.note("")
        return ui.card(ui.heading(camera.name), state, picture).apply {
            tag = {
                val c = Status.cameras.find { it.id == camera.id }.takeIf { Status.running }
                val live = c?.state == CameraState.LIVE
                picture.shown(c?.preview != null)
                c?.preview?.let { picture.setImageBitmap(it) }
                state.text = when {
                    !camera.on -> "Turned off by the owner"
                    c == null && settings.recorders.any { it.id == camera.recorder && it.host.isEmpty() } -> "Waiting for the recorder login from the owner"
                    c == null -> "Not watching"
                    else -> c.state.label + if (live && c.checkSeconds > 0) ", checked every %.1f seconds".format(c.checkSeconds) else ""
                }
                state.setTextColor(ui.color(if (live && !c!!.behind || c?.state == CameraState.CONNECTING) R.color.soft else R.color.bad))
            }
        }
    }

    /** What only a person at the phone can do. Each card goes away when it is done. */
    @SuppressLint("BatteryLife") // this app is exactly the case the exemption is for: a dedicated safety phone
    private fun todoCards(needs: List<String>, noWifi: Boolean): List<View> = buildList {
        if (noWifi) add(ui.card(ui.heading("No Wi-Fi"), ui.text("This phone has no network. Choose the Wi-Fi of the cameras."), ui.button("Choose the Wi-Fi", main = true) { startActivity(Intent(ACTION_WIFI_SETTINGS)) }))
        if ("battery" in needs) add(ui.card(ui.heading("Needed once"), ui.text("Android may stop WatchDog at night to save battery."), ui.button("Let WatchDog run all night", main = true) {
            startActivity(Intent(ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
        }))
        if ("notifications" in needs) add(ui.card(ui.heading("Needed once"), ui.text("Alerts can not show on this phone yet."), ui.button("Allow notifications", main = true) { permission(Manifest.permission.POST_NOTIFICATIONS) {} }))
        if ("camera" in needs) add(ui.card(ui.heading("Needed once"), ui.text("The owner wants to use this phone's own camera."), ui.button("Allow the camera", main = true) { permission(Manifest.permission.CAMERA) { GuardService.start(this@MainActivity) } }))
        if (!settings.makerDone && !Lock.possible(this@MainActivity)) {
            val steps = when (Build.MANUFACTURER.lowercase()) {
                "realme", "oppo", "oneplus" -> "tap Battery usage, and allow auto launch, foreground activity and background activity."
                "xiaomi", "redmi", "poco" -> "turn on Autostart, and set Battery saver to No restrictions."
                "vivo", "iqoo" -> "tap Battery, and allow background power use and Autostart."
                "samsung" -> "tap Battery and choose Unrestricted. Then add WatchDog to Never sleeping apps in the phone's battery settings."
                else -> "tap Battery, and choose Unrestricted. If there is an Autostart switch, turn it on."
            }
            add(ui.card(
                ui.heading("Needed once"), ui.text("Open the app settings, $steps"), ui.button("Open the app settings") { appSettings() },
                ui.text("Then set a screen lock on this phone that only the owner knows, so nobody can close or remove WatchDog. This page still shows."),
                ui.button("Both are done") { settings.makerDone = true; refresh() },
            ))
        }
    }

    /** Android asks only twice. After that, only its settings page helps. */
    private fun permission(permission: String, then: () -> Unit) {
        if (checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED) return then()
        val p = storage(this).getSharedPreferences("asked", MODE_PRIVATE)
        if (p.getBoolean(permission, false) && !shouldShowRequestPermissionRationale(permission)) {
            toast("Allow it on this page, under Permissions")
            return appSettings()
        }
        p.edit().putBoolean(permission, true).apply()
        afterPermission = then
        requestPermissions(arrayOf(permission), 1)
    }

    private fun appSettings() = startActivity(Intent(ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))

    override fun onRequestPermissionsResult(code: Int, permissions: Array<String>, results: IntArray) {
        val then = afterPermission
        afterPermission = null
        if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) then?.invoke()
        refresh()
    }

    // ---- Alerts --------------------------------------------------------------------

    private fun alertsPage() {
        val list = ui.column(pad = 16)
        var shownId = -1L
        page(list, refresh = {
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
                    list.addView(ui.card(ui.heading(a.text.ifEmpty { "${label(a.species)}, ${(a.confidence * 100).toInt()}% sure" }), ui.note("${a.camera}, $time"), photo))
                }
            }
        })
    }
}
