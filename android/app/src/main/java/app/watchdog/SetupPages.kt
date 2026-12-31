package app.watchdog

import android.Manifest
import android.app.AlertDialog
import android.os.Build
import android.text.InputType
import android.view.View
import android.widget.EditText
import android.widget.ImageView
import android.widget.ProgressBar
import android.widget.RadioButton
import android.widget.RadioGroup
import app.watchdog.core.Finder
import app.watchdog.core.Found
import app.watchdog.core.LinkCode
import app.watchdog.core.Linked
import app.watchdog.core.Login
import app.watchdog.core.RtspUrl
import app.watchdog.core.RtspUrl.Brand
import app.watchdog.core.ServerConfig
import app.watchdog.core.link
import app.watchdog.core.listChannels
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface

/**
 * Setting up, made for someone who does it once and alone: find the cameras, choose what to
 * watch for, link the owner's account, keep the phone awake. The first time the pages follow
 * each other; later each one is opened from the Setup tab.
 */
class SetupPages(private val a: MainActivity) {
    private val ui get() = a.ui
    private val s get() = a.settings
    private val guided get() = !s.ready

    private fun step(n: Int) = if (guided) "Step $n of 4" else ""

    private fun open(step: String, title: String, back: () -> Unit, vararg views: View, leave: () -> Unit = {}, refresh: () -> Unit = {}) {
        val top = listOfNotNull(
            ui.link("‹ Back") { back() },
            step.takeIf { it.isNotEmpty() }?.let { ui.note(it) },
            ui.text(title, 26f, bold = true).apply { setPadding(0, 0, 0, ui.dp(12)) },
        )
        a.page(ui.column(*top.toTypedArray(), *views, pad = 16), back = back, leave = leave, refresh = refresh)
    }

    fun welcome() = a.page(
        ui.column(
            ui.text("Turn this phone into a guard for your cameras", 30f, bold = true).apply { setPadding(0, ui.dp(32), 0, ui.dp(12)) },
            ui.text("WatchDog looks at your CCTV day and night and warns you of tigers, leopards, bears and people.", color = R.color.soft),
            ui.card(
                ui.heading("Before you start"),
                ui.text("1. Put this phone on its charger, near the Wi-Fi router."),
                ui.text("2. Connect it to the same Wi-Fi as your cameras."),
                ui.text("3. Have the password of your recorder or camera ready."),
            ).apply { (layoutParams as android.widget.LinearLayout.LayoutParams).topMargin = ui.dp(20) },
            ui.button("Set up", main = true) { search() },
            pad = 16,
        ),
    )

    fun menu() {
        val n = s.cameras.size
        a.page(
            ui.column(
                ui.item("Cameras", if (n == 0) "None yet" else s.cameras.joinToString { it.name }) { cameras() },
                ui.item("Watch for", listOfNotNull("Animals".takeIf { s.animals }, "People".takeIf { s.people }).joinToString(" and ").ifEmpty { "Nothing chosen" }) { watchFor() },
                ui.item("Owner's account", if (s.linked) "Linked to ${s.siteName}" else "Not linked. Alerts stay on this phone") { link() },
                ui.item("Keep it running", "Battery and power settings of this phone") { power() },
                ui.item("Test", "Detection, a test alert, and how many cameras this phone can carry") { tests() },
                ui.note("WatchDog ${BuildConfig.VERSION_NAME}"),
                pad = 16,
            ),
            withTabs = true,
        )
    }

    private val home: () -> Unit = { if (guided) welcome() else a.tab(2) }

    // ---- 1. Cameras ------------------------------------------------------------------

    private fun cameras() {
        val rows = s.cameras.map { c ->
            val r = s.recorders.find { it.id == c.recorder }
            ui.card(
                ui.heading(c.name), ui.note(if (r == null) "This phone's own camera" else if (r.brand == Brand.OTHER) r.host else "Number ${c.channel} at ${r.host}"),
                ui.row(ui.link("Rename") { rename(c) }, ui.link("Remove") {
                    a.ask("Remove ${c.name}?", "WatchDog stops watching it.", "Remove") { s.remove(c.id); a.reload(); cameras() }
                }),
            )
        }
        val recorders = s.recorders.map { r ->
            ui.item(if (r.brand == Brand.OTHER) "Camera at ${r.host}" else "Recorder at ${r.host}", "Change the password or the address, or add its other cameras") {
                login(Found(r.host, r.brand), old = r) { cameras() }
            }
        }
        val sharp = ui.check("Use the sharp picture for 1 or 2 cameras. It finds animals farther away.", s.sharp) { s.sharp = it; a.reload() }
        open(
            "", "Cameras", home, *rows.toTypedArray(),
            ui.button("Add cameras", main = true) { search() }.apply { shown(rows.size < Settings.MAX_CAMERAS) },
            ui.heading("Recorders and IP cameras").apply { setPadding(0, ui.dp(24), 0, ui.dp(8)); shown(recorders.isNotEmpty()) },
            *recorders.toTypedArray(), sharp,
        )
    }

    private fun rename(c: Camera) {
        val field = ui.field(c.name, type = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_SENTENCES)
        AlertDialog.Builder(a).setTitle("Name of this camera").setView(ui.column(field, pad = 20)).setNegativeButton("Cancel", null)
            .setPositiveButton("Save") { _, _ ->
                val name = field.string().take(60)
                if (name.isNotEmpty()) {
                    s.change(c.copy(name = s.freeName(name, s.cameras.filter { it.id != c.id })))
                    a.reload()
                    cameras()
                }
            }.show()
    }

    fun search() {
        val status = ui.text("Looking for recorders and cameras on this Wi-Fi…")
        val spinner = ProgressBar(a)
        val list = ui.column()
        val again = ui.button("Search again") { search() }.apply { shown(false) }
        val own = ownAddress()
        open(
            step(1), "Find your cameras", if (guided || s.cameras.isEmpty()) home else { { cameras() } },
            status, spinner, list, again,
            ui.button("Type the address myself") { login(null, back = ::search) },
            ui.button("Use this phone's own camera") { a.permission(Manifest.permission.CAMERA) { s.addPhoneCamera(); added() } },
        )
        fun finish(text: String) { status.text = text; spinner.shown(false); again.shown(true) }
        if (own == null) return finish("This phone is not on a Wi-Fi. Connect it to the same Wi-Fi as your cameras, then search again.")
        a.background({ Finder.find(own) }) { r ->
            val found = r.getOrDefault(emptyList())
            finish(
                if (found.isEmpty()) "Nothing found. Is this phone on the same Wi-Fi as your recorder, and is the recorder on?"
                else if (found.size == 1) "Found 1 device. Tap it." else "Found ${found.size} devices. If you have a recorder, choose it: it has all your cameras.",
            )
            for (f in found.take(20)) {
                val known = s.recorders.any { it.host == f.host }
                val what = if (f.channels > 1) "Recorder with ${f.channels} cameras" else if (f.brand == null) "Recorder or camera" else "${f.brand!!.label} device"
                list.addView(ui.item(what, listOfNotNull(f.name.ifEmpty { null }, f.host, "already added".takeIf { known }).joinToString(", ")) { login(f, back = ::search) })
            }
        }
    }

    /** Null [found]: the person types the address. [old]: change this recorder instead of adding one. */
    private fun login(found: Found?, old: Recorder? = null, back: () -> Unit) {
        val address = ui.field(old?.host ?: found?.host.orEmpty(), "192.168.0.11", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val user = ui.field(old?.user ?: "admin")
        val password = ui.field("", "", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        val see = ui.check("Show the password", false) {
            password.inputType = InputType.TYPE_CLASS_TEXT or if (it) InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD else InputType.TYPE_TEXT_VARIATION_PASSWORD
            password.setSelection(password.text.length)
        }
        val brands = RadioGroup(a)
        val ids = listOf(Brand.CP_PLUS, Brand.HIKVISION).associateWith { View.generateViewId() }
        val unsure = View.generateViewId()
        for ((b, id) in ids) brands.addView(RadioButton(a).apply { text = b.label; this.id = id; textSize = 16f; minHeight = ui.dp(48) })
        brands.addView(RadioButton(a).apply { text = "I am not sure"; id = unsure; textSize = 16f; minHeight = ui.dp(48) })
        brands.check(ids[old?.brand ?: found?.brand] ?: unsure)
        val askBrand = found?.brand == null
        val result = ui.badge("", false).apply { shown(false) }
        val busy = ProgressBar(a).apply { shown(false) }
        val retry = ui.link("The password is right, try it once more") {
            s.loginGuard().forget()
            result.text = "Ready. Press Connect for one more try."
        }.apply { shown(false) }
        lateinit var connect: View
        connect = ui.button("Connect", main = true) {
            val typed = address.string()
            val parts = RtspUrl.parts(typed)
            val host = parts?.host ?: typed.removePrefix("http://").removePrefix("https://").trimEnd('/')
            if (!Regex("""[\w.-]+(:\d{1,5})?""").matches(host)) return@button a.toast("The address should look like 192.168.0.11")
            val secret = password.text.toString().ifEmpty { parts?.password.orEmpty() }.ifEmpty { old?.let(s::password).orEmpty() }
            if (secret.isEmpty()) return@button a.toast("Type the password of the recorder or camera.")
            val name = parts?.user?.ifEmpty { null } ?: user.string()
            val own = parts != null && parts.path != "/"
            val chosen = ids.entries.find { it.value == brands.checkedRadioButtonId }?.key
            val choices = if (own) listOf(Brand.OTHER) else chosen?.let { listOf(it) } ?: listOf(Brand.CP_PLUS, Brand.HIKVISION)
            connect.isEnabled = false
            busy.shown(true)
            result.shown(false)
            retry.shown(false)
            a.background({
                val c = listChannels(s.loginGuard(), choices, host, name, secret, found?.channels ?: 0, parts?.path.orEmpty()) { n ->
                    a.runOnUiThread { result.text = "Password accepted. Looking at camera $n."; result.shown(true) }
                }
                c to Recorder("", c.brand, host, name, if (own) parts!!.path else "")
            }) { r ->
                connect.isEnabled = true
                busy.shown(false)
                val (c, recorder) = r.getOrNull() ?: return@background run { result.text = "That did not work. Check the address."; result.shown(true) }
                if (c.login == Login.OK && c.numbers.isNotEmpty()) return@background choose(recorder, secret, c.numbers, old) { login(found, old, back) }
                result.shown(true)
                retry.shown(c.login == Login.REFUSED)
                result.text = when (c.login) {
                    Login.REFUSED -> "The password or user name was refused. WatchDog does not try it again, because recorders lock after a few wrong tries. Correct it, then press Connect."
                    Login.UNREACHABLE -> "No answer from $host. Is this phone on the same Wi-Fi as the recorder?"
                    else -> "The device answered, but shows no camera this way. If you know its full video address (it starts with rtsp://), type it as the address."
                }
            }
        }
        open(
            step(1), if (old != null) "Change the login" else "Connect to it", back,
            ui.card(
                *listOfNotNull(
                    ui.labelled("Address", address),
                    ui.note("Make").takeIf { askBrand }?.apply { setPadding(0, ui.dp(12), 0, 0) }, brands.takeIf { askBrand },
                    ui.labelled("User name", user), ui.labelled(if (old == null) "Password" else "Password (empty: keep the saved one)", password), see,
                    ui.note("This is the password you use for the recorder or its app. It stays on this phone."),
                ).toTypedArray(),
            ),
            result, retry, busy, connect,
        )
    }

    private fun choose(r: Recorder, password: String, numbers: List<Int>, old: Recorder?, back: () -> Unit) {
        if (old != null) s.move(old, r.host) // the same recorder at a new address keeps its cameras
        val rec = s.recorders.find { it.host == r.host && it.path == r.path }
        val have = s.cameras.filter { it.recorder != null && it.recorder == rec?.id }.map { it.channel }
        val fresh = numbers - have.toSet()
        if (fresh.isEmpty()) { s.add(r, password, emptyList()); return added() }
        val room = Settings.MAX_CAMERAS - s.cameras.size
        val boxes = fresh.mapIndexed { i, n -> n to ui.check(if (r.brand == Brand.OTHER) "This camera" else "Camera $n", i < room) }
        open(
            step(1), "Which cameras?", back,
            ui.badge(if (numbers.size == 1) "Connected. 1 camera found." else "Connected. ${numbers.size} cameras found.", true),
            ui.card(*boxes.map { it.second }.toTypedArray()).apply { (layoutParams as android.widget.LinearLayout.LayoutParams).topMargin = ui.dp(12) },
            ui.note("You can switch each camera off later, for example one that gives false alerts. One phone can watch up to ${Settings.MAX_CAMERAS} cameras."),
            ui.button("Add these cameras", main = true) {
                val picked = boxes.filter { it.second.isChecked }.map { it.first }
                if (picked.size > room) return@button a.toast("One phone can watch up to ${Settings.MAX_CAMERAS} cameras. Choose $room or fewer.")
                if (picked.isEmpty() && have.isEmpty()) return@button a.toast("Choose at least one camera.")
                s.add(r, password, picked)
                added()
            },
        )
    }

    private fun added() {
        a.reload()
        if (guided) watchFor() else cameras()
    }

    /** This phone's address on the Wi-Fi. */
    private fun ownAddress(): InetAddress? = try {
        NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
            .sortedByDescending { it.name.startsWith("wlan") || it.name.startsWith("eth") }
            .flatMap { it.inetAddresses.toList() }.firstOrNull { it is Inet4Address && it.isSiteLocalAddress }
    } catch (_: java.io.IOException) {
        null
    }

    // ---- 2. What to watch for ------------------------------------------------------------

    fun watchFor() {
        val animals = ui.check("Tigers, leopards and bears", s.animals)
        val time = InputType.TYPE_CLASS_DATETIME or InputType.TYPE_DATETIME_VARIATION_TIME
        val from = ui.field(clockText(if (s.people) s.peopleFrom else 22 * 60), "22:00", time)
        val until = ui.field(clockText(if (s.people) s.peopleUntil else 6 * 60), "06:00", time)
        val seconds = ui.field(s.peopleSeconds.toString(), type = InputType.TYPE_CLASS_NUMBER)
        val hours = ui.column(
            ui.row(ui.labelled("From (24-hour time)", from), ui.labelled("Until", until)),
            ui.note("The same time in both boxes means day and night."),
            ui.labelled("Warn only if they stay this many seconds", seconds),
        ).apply { shown(s.people) }
        val people = ui.check("People", s.people) { hours.shown(it) }
        val alarm = ui.check("Also sound an alarm on this phone", s.alarmHere)
        open(
            step(2), "What should WatchDog watch for?", if (guided) ::search else home,
            ui.card(ui.heading("Dangerous animals"), animals, ui.note("Day and night.")),
            ui.card(ui.heading("Intruders"), people, hours),
            ui.card(alarm),
            ui.button(if (guided) "Next" else "Save", main = true) {
                val f = parseClock(from.string())
                val u = parseClock(until.string())
                if (people.isChecked && (f == null || u == null)) return@button a.toast("Write the time like 22:00")
                if (!animals.isChecked && !people.isChecked) return@button a.toast("Choose animals, people or both.")
                s.animals = animals.isChecked
                s.people = people.isChecked
                if (f != null && u != null) { s.peopleFrom = f; s.peopleUntil = u }
                s.peopleSeconds = seconds.string().toIntOrNull()?.coerceIn(0, 600) ?: 0
                s.alarmHere = alarm.isChecked
                a.reload()
                if (guided) link() else a.tab(2)
            },
        )
    }

    // ---- 3. The owner's account ------------------------------------------------------------

    fun link() {
        val next = { if (guided) power() else a.tab(0) }
        if (s.linked && !(Status.running && Status.server == app.watchdog.core.SendState.KEY_REFUSED)) {
            return open(
                step(3), "Owner's account", if (guided) ::watchFor else home,
                ui.badge("Linked to ${s.siteName}", true),
                ui.button(if (guided) "Next" else "Done", main = true) { next() },
                ui.button("Unlink this phone") {
                    a.ask("Unlink this phone?", "The owner gets no more alerts from it.", "Unlink") { s.unlink(); a.reload(); link() }
                },
            )
        }
        val camera = ImageView(a).apply { adjustViewBounds = true; contentDescription = "Picture of the camera, to scan the code"; shown(false) }
        var scanner: QrScanner? = null
        val code = ui.field("", "1234 5678", InputType.TYPE_CLASS_PHONE)
        val server = ui.field(s.serverUrl.ifEmpty { BuildConfig.SERVER }, "https://", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val result = ui.badge("", false).apply { shown(false) }
        var working = false

        fun say(text: String, good: Boolean = false) {
            result.text = text
            result.setTextColor(ui.color(if (good) R.color.good else R.color.bad))
            result.shown(true)
        }
        fun trade(c: LinkCode) {
            if (working) return
            val url = c.server ?: server.string()
            if (url.isEmpty()) return say("Type the server address too, or scan the QR code.")
            ServerConfig.addressProblem(url)?.let { return say(it) }
            working = true
            say("Linking. A sleeping server can take half a minute.", good = true)
            a.background({ link(url, c.code, "${Build.MANUFACTURER.replaceFirstChar { it.uppercase() }} ${Build.MODEL}", BuildConfig.VERSION_NAME) }) { r ->
                working = false
                val done: Linked = r.getOrElse { return@background say(it.message ?: "That did not work.") }
                s.serverUrl = done.config.url
                s.siteKey = done.config.key
                if (done.siteName.isNotEmpty()) s.siteName = done.siteName
                s.muted = emptySet()
                s.forgetPhotos()
                a.reload()
                a.toast("Linked to ${s.siteName}")
                next()
            }
        }
        lateinit var scan: View
        scan = ui.button("Scan the QR code", main = true) {
            a.permission(Manifest.permission.CAMERA) {
                scan.shown(false)
                camera.shown(true)
                scanner = QrScanner(a, camera, onText = { text ->
                    val c = LinkCode.parse(text)
                    if (c == null) { if (!working) say("This is not a WatchDog code.") } else { scanner?.stop(); camera.shown(false); scan.shown(true); trade(c) }
                }, onProblem = { camera.shown(false); scan.shown(true); say("The camera did not start. Type the code instead.") }).also { it.start() }
            }
        }
        open(
            step(3), "Link the owner's account", if (guided) ::watchFor else home,
            ui.card(
                ui.text("Alerts then reach the owner by phone, wherever they are."),
                ui.text("On the owner's phone or computer, open the WatchDog owner app, sign in, and tap Link the site phone. It shows a code."),
                scan, camera,
            ),
            result,
            ui.card(
                ui.heading("Or type the code"), ui.labelled("Code", code), ui.labelled("Server address", server).apply { shown(BuildConfig.SERVER.isEmpty()) },
                ui.button("Link") { LinkCode.parse(code.string())?.let(::trade) ?: say("The code has 8 digits.") },
            ),
            ui.link("Skip for now. Alerts stay on this phone") { next() }.apply { shown(guided) },
            leave = { scanner?.stop() },
        )
    }

    // ---- 4. Keep it running ------------------------------------------------------------------

    private fun power() {
        val list = ui.column()
        var shown: List<String>? = null
        val maker = Build.MANUFACTURER.lowercase()
        val steps = when {
            maker in setOf("realme", "oppo", "oneplus") -> "Open the app settings, tap Battery usage, and allow auto launch, foreground activity and background activity."
            maker in setOf("xiaomi", "redmi", "poco") -> "Open the app settings, turn on Autostart, and set Battery saver to No restrictions."
            maker in setOf("vivo", "iqoo") -> "Open the app settings, tap Battery, and allow background power use and Autostart."
            maker == "samsung" -> "Open the app settings, tap Battery and choose Unrestricted. Then add WatchDog to Never sleeping apps in the phone's battery settings."
            else -> "Open the app settings, tap Battery, and choose Unrestricted. If there is an Autostart switch, turn it on."
        }
        open(
            step(4), "Keep it running", if (guided) ::link else home,
            list,
            ui.card(ui.heading(if (maker.length < 2 || maker == "unknown") "One more setting" else "One more setting on ${Build.MANUFACTURER.replaceFirstChar { it.uppercase() }} phones"), ui.text(steps), ui.button("Open the app settings") { a.appSettings() }),
            ui.card(ui.heading("Place and power"), ui.text("Leave the phone on its charger, out of the sun and with air around it, near the Wi-Fi. If the phone has a battery protection setting that stops charging at 80%, turn it on.")),
            ui.button(if (guided) "Start watching" else "Done", main = true) {
                if (!guided) return@button a.tab(2)
                s.ready = true
                a.tab(0)
                if (!s.on) a.toggle()
            },
            refresh = {
                val todo = a.phoneFixes()
                if (shown != todo.map { it.first }) {
                    shown = todo.map { it.first }
                    list.removeAllViews()
                    todo.forEach { (text, label, action) -> list.addView(ui.card(ui.text(text), ui.button(label) { action() })) }
                    if (todo.isEmpty()) list.addView(ui.card(ui.badge("Android lets WatchDog run all night.", true)))
                }
            },
        )
    }

    // ---- Tests ---------------------------------------------------------------------------------

    private fun tests() {
        fun result() = ui.badge("", true).apply { shown(false) }
        fun android.widget.TextView.say(text: String, good: Boolean) { this.text = text; setTextColor(ui.color(if (good) R.color.good else R.color.bad)); shown(true) }
        val detection = result()
        val alert = result()
        lateinit var one: View
        one = ui.button("Test detection") {
            one.isEnabled = false
            detection.say("Testing. This takes a few seconds.", true)
            a.selfTest { text, good -> detection.say(text, good); one.isEnabled = true }
        }
        lateinit var two: View
        two = ui.button("Send a test alert") {
            if (!s.linked) return@button alert.say("Link the owner's account first.", false)
            if (s.cameras.isEmpty()) return@button alert.say("Add a camera first.", false)
            two.isEnabled = false
            alert.say("Sending.", true)
            a.testAlert { text, good -> alert.say(text, good); two.isEnabled = true }
        }
        open(
            "", "Test", home,
            ui.card(ui.heading("Detection"), ui.text("Looks for the tiger in a stored photo, and measures how fast this phone is."), one, detection, ui.note("Photo: にほ on Flickr, CC BY 2.0")),
            ui.card(ui.heading("Alert"), ui.text("Sends a test alert to the owner's app."), two, alert),
            ui.card(
                ui.heading("10 cameras"),
                ui.text("Opens your cameras again and again until there are 10, and checks every picture. This shows whether the phone is strong enough. No alerts are raised, and your site is not guarded during the test."),
                ui.button(if (s.loadTest) "End the test" else "Start the 10-camera test") { a.toggleLoadTest() },
            ),
        )
    }

    private fun EditText.string() = text.toString().trim()
    private fun clockText(m: Int) = "%02d:%02d".format(m / 60, m % 60)
    private fun parseClock(s: String): Int? {
        val m = Regex("""(\d{1,2})[:.](\d{2})""").matchEntire(s) ?: return null
        val (h, min) = m.destructured.let { (x, y) -> x.toInt() to y.toInt() }
        return if (h < 24 && min < 60) h * 60 + min else null
    }
}
