package app.watchdog

import ai.onnxruntime.OrtEnvironment
import android.Manifest
import android.app.ActivityManager
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.net.wifi.WifiManager
import android.os.Debug
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleService
import app.watchdog.core.Alert
import app.watchdog.core.Beat
import app.watchdog.core.Command
import app.watchdog.core.CoverMonitor
import app.watchdog.core.Detection
import app.watchdog.core.Detector
import app.watchdog.core.Diary
import app.watchdog.core.Finder
import app.watchdog.core.Level
import app.watchdog.core.Login
import app.watchdog.core.LoginGuard
import app.watchdog.core.MotionGate
import app.watchdog.core.Pace
import app.watchdog.core.Problem
import app.watchdog.core.Problems
import app.watchdog.core.RtspUrl
import app.watchdog.core.RuleWatcher
import app.watchdog.core.SendState
import app.watchdog.core.SiteSettings
import app.watchdog.core.Uplink
import app.watchdog.core.SecurityDetector
import app.watchdog.core.ViewMonitor
import app.watchdog.core.YoloModel
import app.watchdog.core.ZoneAlert
import app.watchdog.core.ZoneWatcher
import app.watchdog.core.listChannels
import app.watchdog.core.objects
import app.watchdog.core.smallGrey
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import kotlin.concurrent.thread
import org.json.JSONArray
import org.json.JSONObject

/** What the screen shows. Written by the service, read by the activity. */
object Status {
    class Camera(val id: String, val name: String) {
        @Volatile var state = CameraState.CONNECTING
        @Volatile var preview: Bitmap? = null
        @Volatile var checkSeconds = 0.0
        @Volatile var behind = false
    }

    @Volatile var running = false
    @Volatile var cameras: List<Camera> = emptyList()
    @Volatile var detectMs = 0.0
    @Volatile var memoryMb = 0
    @Volatile var server = SendState.WAITING
    @Volatile var waiting = 0
    @Volatile var lastAlert = 0L
    @Volatile var screenOpen = false
    @Volatile var problems: List<Problem> = emptyList()
}

fun loadDetector(context: Context, animals: Boolean, people: Boolean): Detector {
    val env = OrtEnvironment.getEnvironment().apply { setTelemetry(false) }
    // Half the processor cores: about as fast as all of them, because phones mix fast and slow ones, and cooler.
    val threads = (Runtime.getRuntime().availableProcessors() / 2).coerceIn(2, 4)
    fun file(name: String) = context.assets.open(name).use { it.readBytes() }
    return Detector(
        if (animals) YoloModel(env, file("watchdog-v0.onnx"), mapOf("tiger" to "tiger", "leopard" to "leopard", "bear" to "sloth_bear"), threads) else null,
        if (people) SecurityDetector(env, file("scout.onnx"), file("judge.onnx"), threads) else null,
    )
}

/** Watches the cameras day and night, and does what the owner sets in the owner's app. Nobody can stop it from the phone's screen. */
class GuardService : LifecycleService() {
    private lateinit var settings: Settings
    private lateinit var uplink: Uplink
    private lateinit var log: AlertLog
    private lateinit var diary: Diary
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    @Volatile private var session: Session? = null
    private lateinit var guard: LoginGuard
    private var cameraAllowed = false
    @Volatile private var ended = false
    @Volatile private var stoppedFor = 0L
    private val main = Handler(Looper.getMainLooper())
    private val uplinkThread = thread(name = "uplink", start = false) { uplinkLoop() }
    private val wakeThread = thread(name = "wake", start = false) { wakeLoop() }
    private val jobs = Executors.newSingleThreadExecutor()

    /** Everything that is started and stopped together. */
    private inner class Session(val plan: Plan, val sources: List<FrameSource>) {
        @Volatile var stopped = false
        @Volatile var lastLoop = SystemClock.elapsedRealtime()
        val started = now()
        val photoWanted: MutableSet<String> = ConcurrentHashMap.newKeySet()
        val photos = ConcurrentHashMap<String, ByteArray>()
        val thread = thread(name = "detect", start = false) { detectLoop(this) }
    }

    override fun onCreate() {
        super.onCreate()
        settings = Settings(this)
        uplink = Uplink(File(storage(this).filesDir, "outbox"), settings::server, BuildConfig.VERSION_NAME, onNews = ::news)
        log = AlertLog(this)
        diary = diary(this)
        guard = settings.loginGuard()
        channels(this)
        cameraAllowed = goForeground() // first of all: Android stops a service of a sleeping phone within seconds
        if (settings.alive > 0 && settings.on) stoppedFor = ((System.currentTimeMillis() - settings.alive) / 1000).coerceAtLeast(0).let { if (it < 60) 0 else it }
        diary.add(now(), "start", if (stoppedFor > 0) "was not running" else "", if (stoppedFor > 0) mapOf("seconds" to stoppedFor) else emptyMap())
        settings.recorders.filter { it.state == "checking" }.forEach { r -> settings.change(r.id) { it.copy(state = "") } }
        ContextCompat.registerReceiver(this, goingOff, IntentFilter(Intent.ACTION_SHUTDOWN), ContextCompat.RECEIVER_EXPORTED)
        uplinkThread.start()
        wakeThread.start()
    }

    private val goingOff = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent?) {
            val done = goAsync()
            thread { try { uplink.heartbeat(report().put("going_off", true)) } finally { done.finish() } }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        cameraAllowed = goForeground()
        if (!settings.busy) {
            stopSelf()
            return START_NOT_STICKY
        }
        scheduleCheck(this)
        val waitingForCamera = session?.sources?.any { it.state == CameraState.NEEDS_TAP } == true && cameraAllowed
        if (waitingForCamera) endSession()
        refreshSession()
        synchronized(wake) { wake.notifyAll() }
        return START_STICKY
    }

    /** Starts, stops or restarts watching when the owner changed something. On the main thread. */
    private fun refreshSession() {
        if (settings.shut()) return
        val plan = settings.plan()
        if (session?.plan == plan) return
        endSession()
        if (plan.cameras.isNotEmpty()) beginSession(plan)
        getSystemService(NotificationManager::class.java).notify(ID_RUNNING, notification())
    }

    /** Returns whether the phone's own camera may be used: Android allows that only if the app was opened first. */
    private fun goForeground(): Boolean {
        val n = notification()
        val wants = settings.usesPhoneCamera &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        if (wants) try {
            ServiceCompat.startForeground(
                this, ID_RUNNING, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
            return true
        } catch (e: RuntimeException) { // after a restart of the phone
            Log.w(TAG, "Camera not allowed yet: ${e.javaClass.simpleName}")
            tell(this, ID_TAP, "Tap to turn the camera back on", "The phone restarted. WatchDog cannot see until you open it.")
        }
        try {
            ServiceCompat.startForeground(this, ID_RUNNING, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } catch (e: RuntimeException) { // carry on as long as Android lets us; the next check tries again
            Log.w(TAG, "Not in the foreground: ${e.javaClass.simpleName}")
        }
        return false
    }

    private fun beginSession(plan: Plan) {
        if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "watchdog:guard").apply { acquire() }
            @Suppress("DEPRECATION") // the newer mode only works while the screen is on
            wifiLock = applicationContext.getSystemService(WifiManager::class.java)
                .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "watchdog:guard").apply { acquire() }
        }
        if (settings.usesPhoneCamera && !cameraAllowed) cameraAllowed = goForeground()
        val sources = plan.cameras.map { c ->
            if (c.url == null) PhoneCameraSource(this, c.id, c.name, this, cameraAllowed) else RtspSource(this, c.id, c.name, c.url, guard)
        }
        Status.cameras = sources.map { Status.Camera(it.id, it.name) }
        Status.running = true
        if (cameraAllowed) getSystemService(NotificationManager::class.java).cancel(ID_TAP)
        session = Session(plan, sources).also { s ->
            sources.forEach { it.start() }
            s.thread.start()
        }
    }

    private fun endSession() {
        session?.let { s ->
            s.stopped = true
            s.sources.forEach { it.stop() }
            s.thread.interrupt()
        }
        session = null
        Status.running = false
        Status.cameras = emptyList()
    }

    override fun onDestroy() {
        ended = true
        unregisterReceiver(goingOff)
        uplinkThread.interrupt()
        wakeThread.interrupt()
        jobs.shutdownNow()
        endSession()
        wakeLock?.release()
        wifiLock?.release()
        if (settings.busy) scheduleCheck(this, 10_000) // Android stopped us, not the owner
        super.onDestroy()
    }

    // ---- looking ----------------------------------------------------------------

    private class PerCamera(setup: CameraSetup) {
        val rules = RuleWatcher(setup.setting.rules())
        val animals = setup.setting.animals
        val people = setup.setting.peopleAnywhere
        val zones = ZoneWatcher(setup.setting.zones)
        val view = ViewMonitor().takeIf { setup.setting.zones.isNotEmpty() }
        var restUntil = 0.0
        val motion = MotionGate()
        val cover = CoverMonitor()
        val pace = Pace()
        val before = ArrayDeque<Pair<Double, ByteArray>>() // pictures from just before an alert
    }

    private fun detectLoop(s: Session) {
        try {
            loadDetector(this, s.plan.cameras.any { it.setting.animals }, s.plan.cameras.any { it.setting.people || it.setting.zones.isNotEmpty() } || s.plan.loadTest).use { detector ->
                val state = s.plan.cameras.associate { it.id to PerCamera(it) }
                val loadTest = s.plan.loadTest
                var statusAt = 0L
                while (!s.stopped) {
                    s.lastLoop = SystemClock.elapsedRealtime()
                    if (s.lastLoop - statusAt > 5000) {
                        statusAt = s.lastLoop
                        Status.memoryMb = (Debug.getPss() / 1024).toInt()
                        val interval = 1 / picturesPerSecond(phoneStatus(this))
                        s.sources.forEach { it.interval = interval }
                    }
                    var idle = true
                    for ((i, source) in s.sources.withIndex()) { // in turn, so a busy camera cannot starve the others
                        val view = Status.cameras.getOrNull(i)
                        view?.state = source.state
                        val frame = source.take() ?: continue
                        idle = false
                        s.lastLoop = SystemClock.elapsedRealtime()
                        look(source, frame, state.getValue(source.id), detector, s.plan.alarmHere, loadTest)
                        val st = state.getValue(source.id)
                        st.pace.checked(now())
                        view?.checkSeconds = st.pace.seconds
                        view?.behind = st.pace.behind
                        if (Status.screenOpen) view?.preview = frame.image.toBitmap(480)
                        if (s.photoWanted.remove(source.id)) s.photos[source.id] = frame.image.toJpeg(640)
                    }
                    if (idle) Thread.sleep(30)
                }
            }
        } catch (_: InterruptedException) {
        } catch (e: Throwable) { // never die silently: say so, then let Android restart us clean
            if (s.stopped) return
            Log.e(TAG, "Detection stopped", e)
            diary.error(now(), "crash", e)
            if (now() - settings.crashTold > 6 * 3600) {
                settings.crashTold = now()
                health("WatchDog had a problem on the phone (${e.javaClass.simpleName}) and is restarting.")
            }
            Process.killProcess(Process.myPid())
        }
    }

    private fun look(
        source: FrameSource, frame: Frame, st: PerCamera, detector: Detector, alarmHere: Boolean, loadTest: Boolean,
    ) {
        val camera = source.name
        val grey = smallGrey(frame.image)
        if (st.cover.update(grey, frame.time)) health("$camera may be covered, or the lights went out. Please check it.")
        if (st.view?.update(grey, frame.time) == true) health("$camera was turned or moved. Its zones may not fit any more.")
        val worth = st.motion.shouldDetect(grey, frame.time) || loadTest
        if (!worth || frame.time < st.restUntil) return
        val armed = st.rules.armed(frame.time)
        val wanted = st.zones.wanted(frame.time)
        val animals = armed && st.animals
        val people = armed && st.people || ZoneWatcher.PERSON in wanted || loadTest
        val vehicles = ZoneWatcher.VEHICLE in wanted || loadTest // in the test every camera gets the slow look every ten seconds
        if (!animals && !people && !vehicles) return
        val t = SystemClock.elapsedRealtimeNanos()
        val found = detector.detect(frame.image, source.id, frame.time, animals, people, vehicles)
        val ms = (SystemClock.elapsedRealtimeNanos() - t) / 1e6
        Status.detectMs = if (Status.detectMs == 0.0) ms else Status.detectMs * 0.9 + ms * 0.1
        stats.check(ms)
        // The careful look at people takes long: leave time for the other cameras, and let the phone cool.
        st.restUntil = frame.time + minOf(3.0, ms * 2 / 1000)
        if (found.isNotEmpty()) st.motion.targetSeen(frame.time)
        if (loadTest) return
        for (alert in st.rules.update(camera, found, frame.time)) raise(source.id, alert, null, frame, st, alarmHere)
        for (z in st.zones.update(found, frame.image.width, frame.image.height, grey, frame.time, clear = st.view?.turned != true && !st.cover.covered)) {
            raise(source.id, Alert(camera, z.detection.species, z.zone.name, z.detection.confidence, z.detection, z.time), z, frame, st, alarmHere)
        }
        while (st.before.isNotEmpty() && frame.time - st.before.first().first > 4) st.before.removeFirst()
        if (st.before.isEmpty() || frame.time - st.before.last().first >= 1) st.before.addLast(frame.time to frame.image.toJpeg(960))
    }

    private fun raise(cameraId: String, alert: Alert, zone: ZoneAlert?, frame: Frame, st: PerCamera, alarmHere: Boolean) {
        val photo = frame.image.toJpeg(1280, alert.detection)
        val id = System.currentTimeMillis()
        if (settings.linked) uplink.queueAlert(cameraId, alert, listOf(photo) + st.before.map { it.second }.takeLast(2).reversed(), zone = zone)
        synchronized(wake) { wake.notifyAll() } // send it now
        stats.alerts++
        val title = zone?.let { "${it.text}, ${alert.camera}" } ?: "${label(alert.species)} on ${alert.camera}"
        log.save(id, alert, photo, zone?.text.orEmpty())
        Status.lastAlert = id
        tell(this, ID_ALERT, title, "${(alert.confidence * 100).toInt()}% sure. Check the camera before going outside.", photo)
        if (alarmHere) soundAlarm()
        Log.w(TAG, title)
    }

    @Volatile private var alarmPlaying = false

    private fun soundAlarm() {
        if (alarmPlaying) return
        alarmPlaying = true
        thread(name = "alarm") {
            try {
                val sound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                val player = MediaPlayer().apply {
                    setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build())
                    setDataSource(this@GuardService, sound)
                    isLooping = true
                    prepare()
                    start()
                }
                Thread.sleep(20_000)
                player.release()
            } catch (e: Exception) {
                Log.w(TAG, "No alarm sound: ${e.javaClass.simpleName}")
            } finally {
                alarmPlaying = false
            }
        }
    }

    // ---- telling the server ---------------------------------------------------------

    private val wake = Object()

    private fun health(text: String) = if (settings.loadTest || !settings.linked) Unit else uplink.queueHealth(text, now())

    private val publicKey by lazy { settings.phoneKey.publicKey }
    private val problems = Problems()
    private val beat = Beat()
    private val startedAt = SystemClock.elapsedRealtime()

    private fun uplinkLoop() {
        var wait = 2000L
        var aliveAt = 0L
        var wasTest = settings.loadTest
        while (!ended) {
            try {
                if (settings.shut()) { Thread.sleep(3000); continue }
                val clock = SystemClock.elapsedRealtime()
                if (clock - aliveAt > 30_000) { aliveAt = clock; settings.alive = System.currentTimeMillis() }
                if (wasTest && !settings.loadTest) endLoadTest()
                wasTest = settings.loadTest
                checkProblems()
                keepDiary(clock)
                if (settings.linked) {
                    checkRecorders(clock)
                    uplink.drain()
                    val news = newsworthy()
                    if (uplink.state !in GONE && (forced || beat.due(now(), settings.nextSeconds, news))) {
                        forced = false
                        val ok = uplink.heartbeat(report().put("log", diary.batch()))
                        diary.sent(ok)
                        if (ok) { beat.done(now(), settings.nextSeconds, news); stoppedFor = 0 } else forced = true
                    }
                    if (uplink.state in GONE) return linkEnded()
                    if (uplink.state == SendState.OK) cameraPhotos()
                }
                session?.let { s ->
                    if (clock - s.lastLoop > 120_000) { // detection hangs: only a fresh start helps
                        Log.e(TAG, "Detection hangs, restarting")
                        diary.add(now(), "restart", "detection hung")
                        Process.killProcess(Process.myPid())
                    }
                }
                main.post { if (!ended) { refreshSession(); Lock.update(this, settings) } }
                Status.server = uplink.state
                Status.waiting = uplink.waitingCount()
                wait = if (!settings.linked || uplink.state == SendState.OK || uplink.state == SendState.WAITING) 2000L else minOf(60_000L, wait * 2)
                synchronized(wake) { wake.wait(wait) }
            } catch (_: InterruptedException) {
                return
            } catch (e: Exception) { // this thread must outlive any surprise
                Log.e(TAG, "Uplink problem", e)
                diary.error(now(), "error", e)
                try { Thread.sleep(30_000L) } catch (_: InterruptedException) { return }
            }
        }
    }

    @Volatile private var forced = false

    /** The owner unlinked or replaced this phone: nothing of the site stays on it. */
    private fun linkEnded() {
        val text = if (uplink.state == SendState.REPLACED) "Another phone took over. This phone no longer watches." else "The owner unlinked this phone. It no longer watches."
        settings.wipe()
        diary.clear()
        settings.ended = text
        main.post { Lock.update(this, settings); stop(this) }
    }

    /** Every good answer of the server comes here. */
    private fun news(o: JSONObject) {
        o.optString("site_name").takeIf { it.isNotEmpty() && it != settings.siteName }?.let { settings.siteName = it }
        // An answer to an alert says nothing about the pace. An older server only knows the slow one.
        if (o.has("next_seconds") || o.has("heartbeat_seconds")) {
            val next = o.optInt("next_seconds", o.optInt("heartbeat_seconds", 600)).coerceIn(5, 3600)
            if (next != settings.nextSeconds) settings.nextSeconds = next
        }
        o.optString("account").let { if (it.isNotEmpty() && settings.account.isEmpty()) settings.account = it }
        if (o.has("wake")) o.optString("wake").let { if (it != settings.wake) settings.wake = it }
        if (o.has("rev") && o.optInt("rev") != settings.rev) forced = true // the answer to an alert: fetch the settings now
        o.optJSONObject("settings")?.let { json ->
            try {
                val s = SiteSettings.read(json)
                if (s.rev != settings.rev) { settings.apply(s); forced = true }
            } catch (e: Exception) { // the old settings stay
                settings.error = "The phone could not use the new settings: ${e.message.orEmpty().take(150)}"
                Log.w(TAG, settings.error)
            }
        }
        if (o.has("commands")) {
            val asked = try { Command.readAll(o.optJSONArray("commands")) } catch (e: Exception) { Log.w(TAG, "Bad command: ${e.message}"); emptyList() }
            val ids = asked.map { it.id }.toSet()
            settings.results.let { r -> if (r.keys.any { it !in ids }) settings.results = r.filterKeys { it in ids } } // the server has these
            asked.filter { it.id !in settings.results && running.add(it.id) }.forEach { c -> jobs.execute { carryOut(c) } }
        } else if (o.has("next_seconds") && settings.results.isNotEmpty()) settings.results = emptyMap()
    }

    // ---- what the owner asked for ------------------------------------------------------

    private val running: MutableSet<String> = ConcurrentHashMap.newKeySet()

    private fun answer(id: String, ok: Boolean, text: String) {
        settings.results = settings.results + (id to JSONObject().put("id", id).put("ok", ok).put("text", text))
        running.remove(id)
        synchronized(wake) { wake.notifyAll() }
    }

    private fun carryOut(c: Command) {
        try {
            val r = settings.recorders.find { it.id == c.recorder }
            when (c.type) {
                "search" -> { val n = search(); answer(c.id, n > 0, if (n == 0) "No recorder or camera found on this Wi-Fi." else "Found $n.") }
                "list_channels", "retry_login" -> {
                    if (r == null || r.host.isEmpty()) return answer(c.id, false, "Type the login of this recorder first.")
                    if (c.type == "retry_login") guard.forget(settings.url(r, 1))
                    look(r)
                    val now = settings.recorders.find { it.id == r.id }
                    answer(c.id, now?.state == "ok", when (now?.state) { "ok" -> "${now.channels.size} cameras found."; "refused" -> "The recorder refused the login."; "unreachable" -> "The recorder does not answer."; else -> "No camera found on it." })
                }
                "test_detection" -> selfTest(this).let { (text, ok) -> answer(c.id, ok, text) }
                "test_alert" -> {
                    val camera = settings.cameras.firstOrNull() ?: return answer(c.id, false, "Add a camera first.")
                    val photo = testPicture(this).toJpeg(960)
                    uplink.queueAlert(camera.id, Alert(camera.name, "tiger", "", 0.9f, Detection("tiger", 0.9f, 0f, 0f, 1f, 1f), now()), listOf(photo), test = true)
                    answer(c.id, true, "Sent.")
                }
                "load_test" -> {
                    if (settings.recorders.none { it.host.isNotEmpty() } || settings.cameras.none { it.recorder.isNotEmpty() }) return answer(c.id, false, "This test needs a camera of a recorder.")
                    loadTestId = c.id
                    settings.loadTestUntil = System.currentTimeMillis() + LOAD_TEST_MS
                }
                "stop_load_test" -> { loadTestId?.let { answer(it, false, "Stopped before the end.") }; loadTestId = null; settings.loadTestUntil = 0; answer(c.id, true, "Stopped.") }
                "photo" -> { settings.forgetPhotos(); answer(c.id, true, "New pictures are on their way.") }
                else -> answer(c.id, false, "This version of the site app can not do that.")
            }
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        } catch (e: Exception) {
            Log.w(TAG, "${c.type} failed", e)
            diary.error(now(), "error", e)
            answer(c.id, false, "That did not work (${e.javaClass.simpleName}).")
        }
    }

    @Volatile private var loadTestId: String? = null

    private fun endLoadTest() {
        val cameras = Status.cameras
        val slowest = cameras.maxOfOrNull { it.checkSeconds } ?: 0.0
        val live = cameras.count { it.state == CameraState.LIVE }
        loadTestId?.let {
            answer(
                it, live == cameras.size && cameras.none { c -> c.behind },
                "$live of ${cameras.size} cameras live. Slowest checked every %.1f seconds, %d ms per check, %d MB of memory, %.0f °C.".format(java.util.Locale.ENGLISH, slowest, Status.detectMs.toInt(), Status.memoryMb, phoneStatus(this).temperature),
            )
        }
        loadTestId = null
    }

    private fun search(): Int {
        val own = ownAddress() ?: return 0
        val found = Finder.find(own).take(20)
        settings.found = JSONArray(found.map { JSONObject().put("host", it.host).put("brand", it.brand?.name ?: "").put("name", it.name).put("channels", it.channels) })
        searched = true
        return found.size
    }

    @Volatile private var searched = false
    private var recordersAt = 0L

    /** New logins are tried once. A recorder that does not answer is asked again later; that is no login. */
    private fun checkRecorders(clock: Long) {
        if (!searched && settings.cameras.isEmpty() && running.add("first-search")) jobs.execute { search() }
        val again = clock - recordersAt > if (settings.nextSeconds < 60) 30_000 else 600_000
        if (again) recordersAt = clock
        for (r in settings.recorders) {
            if (r.host.isEmpty() || !(r.state.isEmpty() || again && r.state == "unreachable")) continue
            settings.change(r.id) { it.copy(state = "checking") }
            jobs.execute { look(r) }
        }
    }

    /** Logs in and lists the cameras of a recorder. */
    private fun look(r: Recorder) {
        val brands = r.brand?.let { listOf(it) } ?: listOf(RtspUrl.Brand.CP_PLUS, RtspUrl.Brand.HIKVISION)
        val known = settings.found.objects().find { it.optString("host") == r.host }?.optInt("channels") ?: 0
        val c = listChannels(guard, brands, r.host, r.user, settings.password(r.id), known, r.path)
        val state = when {
            c.login == Login.REFUSED -> "refused"
            c.login == Login.UNREACHABLE -> "unreachable"
            c.numbers.isEmpty() -> "no_cameras"
            else -> "ok"
        }
        settings.change(r.id) { now ->
            if (now.login != r.login) now.copy(state = "") // the owner typed another one meanwhile
            else now.copy(state = state, channels = if (state == "ok") c.numbers else now.channels, brand = if (state == "ok") c.brand else now.brand)
        }
        synchronized(wake) { wake.notifyAll() }
    }

    // ---- how things are ------------------------------------------------------------------

    private fun checkProblems() {
        val t = now()
        problems.phone(t, phoneFacts(this))
        val s = session
        if (s != null) {
            val names = settings.cameras.associateBy { it.id }
            val dark = s.sources.filter { t - maxOf(it.lastFrame, s.started) > DARK_SECONDS }
            val by = s.sources.filter { it.id in names }.groupBy { names.getValue(it.id).recorder }
            for ((recorder, cameras) in by) {
                val whole = recorder.isNotEmpty() && cameras.size > 1 && cameras.all { it in dark }
                val refused = cameras.any { it.state == CameraState.PASSWORD_REFUSED }
                if (recorder.isNotEmpty()) {
                    problems.set(t, "recorder:$recorder", if (whole && !refused) Level.BAD else null, "The recorder gives no picture from any camera. Is it on, and connected to the Wi-Fi router?")
                    problems.set(t, "login:$recorder", if (refused) Level.BAD else null, "The recorder refused the login. It is not tried again, so the recorder does not lock. Type the login again.")
                }
                for (c in cameras) problems.set(t, "camera:${c.id}", if (c in dark && !whole && !refused) Level.BAD else null, "${c.name} gives no picture.")
            }
            val slow = Status.cameras.filter { it.behind && it.state == CameraState.LIVE }
            problems.set(t, "slow", if (slow.isNotEmpty() && !s.plan.loadTest) Level.WARN else null, "Cameras are checked only every ${slow.maxOfOrNull { it.checkSeconds }?.toInt()} seconds. The phone is too hot, or has too many cameras.", 60.0)
        }
        for (k in missing(this, settings)) problems.set(t, "setting:$k", Level.BAD, MISSING.getValue(k))
        problems.endRound()
        Status.problems = problems.now
    }

    // ---- for making the app better --------------------------------------------------------

    private class Stats {
        @Volatile var alerts = 0
        var dropouts = 0
        var hottest = 0f
        var lowest = 100
        private var checks = 0
        private var sum = 0.0
        private var longest = 0.0
        @Synchronized fun check(ms: Double) { checks++; sum += ms; longest = maxOf(longest, ms) }
        @Synchronized fun numbers(): Map<String, Number> = mapOf(
            "checks" to checks, "check_ms" to if (checks == 0) 0 else (sum / checks).toInt(), "check_ms_max" to longest.toInt(),
            "slowest_camera_s" to Math.round((Status.cameras.maxOfOrNull { it.checkSeconds } ?: 0.0) * 10) / 10.0,
            "temp_max" to Math.round(hottest * 10) / 10.0, "memory_mb" to Status.memoryMb, "battery_min" to lowest, "alerts" to alerts, "dropouts" to dropouts,
        )
    }

    @Volatile private var stats = Stats()
    private var statsAt = SystemClock.elapsedRealtime()
    private val dark = mutableMapOf<String, Double>()

    private fun keepDiary(clock: Long) {
        phoneStatus(this).let { stats.hottest = maxOf(stats.hottest, it.temperature); stats.lowest = minOf(stats.lowest, it.percent) }
        for (source in session?.takeIf { !it.plan.loadTest }?.sources.orEmpty()) {
            val t = now()
            if (source.state == CameraState.LIVE) dark.remove(source.id)?.let { diary.add(t, "camera", "${source.id} back", mapOf("dark_seconds" to (t - it).toInt())) }
            else if (source.lastFrame > 0 && source.id !in dark) { dark[source.id] = t; stats.dropouts++; diary.add(t, "camera", "${source.id} ${source.state.name.lowercase()}") }
        }
        if (clock - statsAt > 3600_000) {
            statsAt = clock
            val s = stats
            stats = Stats()
            diary.add(now(), "stats", "", s.numbers())
        }
    }

    /** When this changes, the owner is told at once. */
    private fun newsworthy(): String {
        val live = session?.sources?.filter { now() - it.lastFrame < DARK_SECONDS }?.map { it.id }.orEmpty()
        val recorders = settings.recorders.map { "${it.id}${it.state}${it.channels}" }
        return "${settings.rev} ${settings.error} $live $recorders ${settings.found} ${settings.results.keys} ${problems.now.map { it.key + it.level }} ${Lock.active(this)}"
    }

    private fun report(): JSONObject {
        val f = phoneFacts(this)
        val s = session
        val views = Status.cameras.associateBy { it.id }
        val sources = s?.sources?.associateBy { it.id }.orEmpty()
        val all = settings.cameras
        val cameras = all.map { c ->
            val live = sources[c.id]?.let { now() - it.lastFrame < DARK_SECONDS } == true
            val v = views[c.id]
            val state = when {
                !c.on || !settings.on -> "off"
                else -> when (sources[c.id]?.state) {
                    CameraState.LIVE -> if (live) "live" else "unreachable"
                    CameraState.UNREACHABLE -> "unreachable"
                    CameraState.PASSWORD_REFUSED -> "refused"
                    CameraState.NO_SUCH_CAMERA -> "no_camera"
                    CameraState.NEEDS_TAP -> "needs_tap"
                    CameraState.CONNECTING, null -> "connecting"
                }
            }
            JSONObject().put("id", c.id).put("name", c.name).put("channel", c.channel).put("on", c.on).put("online", live).put("state", state)
                .put("check_seconds", Math.round((v?.checkSeconds ?: 0.0) * 10) / 10.0).put("behind", v?.behind == true)
        }
        val recorders = settings.recorders
        val memory = ActivityManager.MemoryInfo().also { getSystemService(ActivityManager::class.java).getMemoryInfo(it) }
        val body = JSONObject()
            .put("can", JSONArray(listOf("zones"))).put("rev", settings.rev).put("error", settings.error).put("watching", settings.on).put("load_test", settings.loadTest)
            .put("cameras_total", all.count { it.on }).put("cameras", JSONArray(cameras))
            .put("cameras_offline", JSONArray(cameras.filter { it.getBoolean("on") && !it.getBoolean("online") }.map { it.getString("name") }))
            .put("recorders", JSONArray(recorders.map { JSONObject().put("id", it.id).put("state", it.state.ifEmpty { "checking" }).put("brand", it.brand?.name ?: "").put("channels", JSONArray(it.channels)) }))
            .put("found", settings.found).put("missing", JSONArray(missing(this, settings))).put("locked", Lock.active(this))
            .put("battery", f.percent).put("charging", f.plugged).put("temp_c", Math.round(f.temperature * 10) / 10.0)
            .put("ts", now()).put("free_mb", f.freeMb).put("network", if (f.onMobileData) "mobile" else if (f.wifiDbm != null) "wifi" else "other")
            .put("since_start", (SystemClock.elapsedRealtime() - startedAt) / 1000)
            .put("phone", JSONObject().put("model", phoneName()).put("android", android.os.Build.VERSION.RELEASE).put("ram_mb", memory.totalMem / 1_000_000).put("check_ms", Status.detectMs.toInt()).put("memory_mb", Status.memoryMb))
            .put("problems", JSONArray(problems.now.map { it.json() })).put("results", JSONArray(settings.results.values.toList()))
        f.wifiDbm?.let { body.put("wifi_dbm", it) }
        if (stoppedFor > 0) body.put("stopped_for", stoppedFor)
        body.put("public_key", publicKey)
        if (settings.rev == 0 && all.isNotEmpty()) body.put( // set up on the phone with version 0.2
            "local",
            JSONObject().put("cameras", JSONArray(all.map { it.json() }))
                .put("recorders", JSONArray(recorders.map { JSONObject().put("id", it.id).put("brand", it.brand?.name ?: "").put("host", it.host) })),
        )
        return body
    }

    /** One open connection that makes the phone report at once. It carries nothing, and nothing depends on it. */
    private fun wakeLoop() {
        var pause = 30_000L
        while (!ended) try {
            val url = settings.wake
            if (!settings.linked || !url.startsWith("https://")) { Thread.sleep(10_000); continue }
            val c = URI(url).toURL().openConnection() as HttpURLConnection
            try {
                c.connectTimeout = 15_000
                c.readTimeout = 120_000
                c.instanceFollowRedirects = false
                if (c.responseCode != 200) throw IOException("HTTP ${c.responseCode}")
                val input = c.inputStream
                val buffer = ByteArray(512)
                while (!ended && settings.wake == url) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    pause = 30_000
                    if (buffer.take(n).any { it > ' '.code }) { forced = true; synchronized(wake) { wake.notifyAll() } } // empty lines only keep it open
                }
            } finally {
                c.disconnect()
            }
            Thread.sleep(pause)
        } catch (_: InterruptedException) {
            return
        } catch (_: Exception) {
            try { Thread.sleep(pause) } catch (_: InterruptedException) { return }
            pause = minOf(pause * 2, 900_000)
        }
    }

    /** One picture of each camera a day, so the owner sees in the owner's app what it sees. */
    private fun cameraPhotos() {
        val s = session?.takeIf { !it.plan.loadTest } ?: return
        val day = System.currentTimeMillis() - 24 * 3600_000L
        for (c in s.sources) if (settings.photoSent(c.id) < day && c.state == CameraState.LIVE) s.photoWanted += c.id
        for ((id, photo) in s.photos) {
            settings.photoSent(id, if (uplink.cameraPhoto(id, photo)) System.currentTimeMillis() else day + 600_000) // failed: again in ten minutes
            s.photos.remove(id)
        }
    }

    private fun notification(): Notification = NotificationCompat.Builder(this, CHANNEL_RUNNING)
        .setSmallIcon(R.drawable.ic_eye)
        .setContentTitle(if (settings.loadTest) "WatchDog test is running" else if (session == null) "WatchDog is ready" else "WatchDog is watching")
        .setContentText(settings.siteName)
        .setOngoing(true)
        .setContentIntent(open(this))
        .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
        .build()

    companion object {
        private var diary: Diary? = null

        /** One for the whole app. It also writes a crash down before Android closes the app. */
        @Synchronized private fun diary(context: Context): Diary = diary ?: Diary(File(storage(context).filesDir, "diary.json")).also { d ->
            diary = d
            val before = Thread.getDefaultUncaughtExceptionHandler()
            Thread.setDefaultUncaughtExceptionHandler { t, e ->
                try { d.error(now(), "crash", e) } catch (_: Throwable) {}
                before?.uncaughtException(t, e)
            }
        }

        const val TAG = "WatchDog"
        /** No picture for this long: the owner is told. */
        const val DARK_SECONDS = 180
        private const val LOAD_TEST_MS = 15 * 60_000L
        private val GONE = setOf(SendState.REPLACED, SendState.UNLINKED)
        private const val CHANNEL_RUNNING = "running"
        private const val CHANNEL_ALERTS = "alerts"
        private const val ID_RUNNING = 1
        private const val ID_ALERT = 2
        private const val ID_TAP = 3

        fun start(context: Context) = ContextCompat.startForegroundService(context, Intent(context, GuardService::class.java))

        /** After linking: the service starts afresh with the new owner. */
        fun restart(context: Context) { stop(context); start(context) }

        fun stop(context: Context) {
            context.stopService(Intent(context, GuardService::class.java))
            context.getSystemService(AlarmManager::class.java).cancel(checkIntent(context))
        }

        private fun open(context: Context) = PendingIntent.getActivity(
            context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )

        private fun checkIntent(context: Context) = PendingIntent.getBroadcast(
            context, 0, Intent(context, RestartReceiver::class.java), PendingIntent.FLAG_IMMUTABLE,
        )

        /** Some phones close apps anyway. This brings WatchDog back within about ten minutes. */
        fun scheduleCheck(context: Context, ms: Long = 10 * 60_000L) = context.getSystemService(AlarmManager::class.java).setAndAllowWhileIdle(
            AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + ms, checkIntent(context),
        )

        private fun channels(context: Context) = context.getSystemService(NotificationManager::class.java).createNotificationChannels(
            listOf(
                NotificationChannel(CHANNEL_RUNNING, "WatchDog is running", NotificationManager.IMPORTANCE_LOW),
                NotificationChannel(CHANNEL_ALERTS, "Alerts", NotificationManager.IMPORTANCE_HIGH),
            ),
        )

        private fun tell(context: Context, id: Int, title: String, text: String, photo: ByteArray? = null) {
            val picture = photo?.let { BitmapFactory.decodeByteArray(it, 0, it.size) }
            val n = NotificationCompat.Builder(context, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_eye).setContentTitle(title).setContentText(text)
                .setPriority(NotificationCompat.PRIORITY_HIGH).setAutoCancel(true).setContentIntent(open(context))
            if (picture != null) n.setLargeIcon(picture).setStyle(NotificationCompat.BigPictureStyle().bigPicture(picture))
            context.getSystemService(NotificationManager::class.java).notify(id, n.build())
        }
    }
}

/** After a restart of the phone, an update of the app, or if Android closed it. */
class RestartReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (!Settings(context).busy) return
        GuardService.scheduleCheck(context)
        try {
            GuardService.start(context)
        } catch (e: RuntimeException) { // battery saving is still on for WatchDog, so Android said no
            Log.e(GuardService.TAG, "Could not restart: ${e.javaClass.simpleName}")
        }
    }
}
