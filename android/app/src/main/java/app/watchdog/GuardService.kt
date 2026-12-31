package app.watchdog

import ai.onnxruntime.OrtEnvironment
import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.RingtoneManager
import android.net.wifi.WifiManager
import android.os.Debug
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleService
import app.watchdog.core.Alert
import app.watchdog.core.CameraReport
import app.watchdog.core.CoverMonitor
import app.watchdog.core.Detector
import app.watchdog.core.MotionGate
import app.watchdog.core.Pace
import app.watchdog.core.PhoneReport
import app.watchdog.core.RuleWatcher
import app.watchdog.core.SendState
import app.watchdog.core.Uplink
import app.watchdog.core.YoloModel
import app.watchdog.core.smallGrey
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import kotlin.concurrent.thread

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
}

fun loadDetector(context: Context, animals: Boolean, people: Boolean): Detector {
    val env = OrtEnvironment.getEnvironment().apply { setTelemetry(false) }
    // Half the processor cores: about as fast as all of them, because phones mix fast and slow ones, and cooler.
    val threads = (Runtime.getRuntime().availableProcessors() / 2).coerceIn(2, 4)
    fun model(file: String, classes: Map<String, String>) =
        YoloModel(env, context.assets.open(file).use { it.readBytes() }, classes, threads)
    return Detector(
        buildList {
            if (animals) add(model("watchdog-v0.onnx", mapOf("tiger" to "tiger", "leopard" to "leopard", "bear" to "sloth_bear")))
            if (people) add(model("yolo11n.onnx", mapOf("person" to "person"))) // still better at people than our own model
        },
    )
}

/** Watches the cameras day and night. Runs until the person presses Stop. */
class GuardService : LifecycleService() {
    private lateinit var settings: Settings
    private lateinit var uplink: Uplink
    private lateinit var log: AlertLog
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var session: Session? = null

    /** Everything that is started and stopped together. */
    private inner class Session(val sources: List<FrameSource>) {
        @Volatile var stopped = false
        @Volatile var lastLoop = SystemClock.elapsedRealtime()
        val photoWanted: MutableSet<String> = ConcurrentHashMap.newKeySet()
        val photos = ConcurrentHashMap<String, ByteArray>()
        val threads = listOf(
            thread(name = "detect", start = false) { detectLoop(this) },
            thread(name = "uplink", start = false) { uplinkLoop(this) },
        )
    }

    override fun onCreate() {
        super.onCreate()
        settings = Settings(this)
        uplink = Uplink(File(filesDir, "outbox"), settings::server, BuildConfig.VERSION_NAME, onNews = settings::news)
        log = AlertLog(this)
        channels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        val cameraAllowed = goForeground()
        if (!settings.on) {
            stopSelf()
            return START_NOT_STICKY
        }
        scheduleCheck(this)
        val again = intent?.action == ACTION_RELOAD
        val waitingForCamera = session?.sources?.any { it.state == CameraState.NEEDS_TAP } == true && cameraAllowed
        if (session == null || again || waitingForCamera) {
            endSession()
            beginSession(cameraAllowed)
        }
        return START_STICKY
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

    private fun beginSession(cameraAllowed: Boolean) {
        val power = getSystemService(PowerManager::class.java)
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "watchdog:guard").apply { acquire() }
        @Suppress("DEPRECATION") // the newer mode only works while the screen is on
        wifiLock = (applicationContext.getSystemService(WIFI_SERVICE) as WifiManager)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "watchdog:guard").apply { acquire() }
        val guard = settings.loginGuard()
        val sources = settings.watched().map { c ->
            if (c.url == null) PhoneCameraSource(this, c.id, c.name, this, cameraAllowed) else RtspSource(this, c.id, c.name, c.url, guard)
        }
        Status.cameras = sources.map { Status.Camera(it.id, it.name) }
        Status.running = true
        if (cameraAllowed) getSystemService(NotificationManager::class.java).cancel(ID_TAP)
        else if (settings.usesPhoneCamera) uplink.queueHealth("The phone restarted. Someone must open WatchDog on it to turn the camera back on.", now())
        session = Session(sources).also { s ->
            sources.forEach { it.start() }
            s.threads.forEach { it.start() }
        }
    }

    private fun endSession() {
        session?.let { s ->
            s.stopped = true
            s.sources.forEach { it.stop() }
            s.threads.forEach { it.interrupt() }
        }
        session = null
        Status.running = false
        wakeLock?.release()
        wakeLock = null
        wifiLock?.release()
        wifiLock = null
    }

    override fun onDestroy() {
        endSession()
        super.onDestroy()
    }

    // ---- looking ----------------------------------------------------------------

    private class PerCamera {
        val motion = MotionGate()
        val cover = CoverMonitor()
        val pace = Pace()
        var toldBehind = false
        val before = ArrayDeque<Pair<Double, ByteArray>>() // pictures from just before an alert
    }

    private fun detectLoop(s: Session) {
        try {
            loadDetector(this, settings.animals, settings.people).use { detector ->
                val rules = RuleWatcher(settings.rules())
                val state = s.sources.associate { it.name to PerCamera() }
                val alarmHere = settings.alarmHere
                val loadTest = settings.loadTest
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
                        look(source, frame, state.getValue(source.name), detector, rules, alarmHere, loadTest)
                        val st = state.getValue(source.name)
                        st.pace.checked(now())
                        view?.checkSeconds = st.pace.seconds
                        view?.behind = st.pace.behind
                        if (st.pace.behind != st.toldBehind) {
                            st.toldBehind = st.pace.behind
                            if (st.toldBehind) health("${source.name} is checked only every ${st.pace.seconds.toInt()} seconds. This phone has too much to do or is too hot.")
                        }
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
            if (now() - settings.crashTold > 6 * 3600) {
                settings.crashTold = now()
                health("WatchDog had a problem on the phone (${e.javaClass.simpleName}) and is restarting.")
            }
            Process.killProcess(Process.myPid())
        }
    }

    private fun look(
        source: FrameSource, frame: Frame, st: PerCamera, detector: Detector, rules: RuleWatcher, alarmHere: Boolean, loadTest: Boolean,
    ) {
        val camera = source.name
        val grey = smallGrey(frame.image)
        if (st.cover.update(grey, frame.time)) health("$camera may be covered, or the lights went out. Please check it.")
        val worth = st.motion.shouldDetect(grey, frame.time) || loadTest
        if (!worth || !rules.armed(frame.time)) return
        val t = SystemClock.elapsedRealtimeNanos()
        val found = detector.detect(frame.image)
        val ms = (SystemClock.elapsedRealtimeNanos() - t) / 1e6
        Status.detectMs = if (Status.detectMs == 0.0) ms else Status.detectMs * 0.9 + ms * 0.1
        if (found.isNotEmpty()) st.motion.targetSeen(frame.time)
        if (loadTest) return
        for (alert in rules.update(camera, found, frame.time)) raise(source.id, alert, frame, st, alarmHere)
        while (st.before.isNotEmpty() && frame.time - st.before.first().first > 4) st.before.removeFirst()
        if (st.before.isEmpty() || frame.time - st.before.last().first >= 1) st.before.addLast(frame.time to frame.image.toJpeg(960))
    }

    private fun raise(cameraId: String, alert: Alert, frame: Frame, st: PerCamera, alarmHere: Boolean) {
        val photo = frame.image.toJpeg(1280, alert.detection)
        val id = System.currentTimeMillis()
        if (settings.linked) uplink.queueAlert(cameraId, alert, listOf(photo) + st.before.map { it.second }.takeLast(2).reversed())
        synchronized(wake) { wake.notifyAll() } // send it now
        log.save(id, alert, photo)
        Status.lastAlert = id
        val title = "${label(alert.species)} on ${alert.camera}"
        tell(this, ID_ALERT, title, "${(alert.confidence * 100).toInt()}% sure. Check the camera before going outside.", photo)
        if (alarmHere && cameraId !in settings.muted) soundAlarm()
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

    private fun health(text: String) = if (settings.loadTest || !settings.linked) Unit else uplink.queueHealth("$text", now())

    private fun uplinkLoop(s: Session) {
        val phone = PhoneWatch(::health)
        val offline = HashSet<String>()
        val started = now()
        var beat = ""
        var wait = 2000L
        while (!s.stopped) {
            try {
                phone.check(phoneStatus(this))
                val t = now()
                for (c in s.sources) {
                    val refused = c.state == CameraState.PASSWORD_REFUSED
                    val bad = refused || t - maxOf(c.lastFrame, started) > OFFLINE_SECONDS
                    if (bad && offline.add(c.name)) {
                        health(
                            if (refused) "${c.name}: the recorder refused the password. WatchDog stopped trying, so the account does not lock."
                            else "${c.name} is offline: no picture for ${OFFLINE_SECONDS / 60} minutes.",
                        )
                    } else if (!bad && c.lastFrame > 0 && offline.remove(c.name)) {
                        health("${c.name} is back.")
                    }
                }
                var ok = uplink.drain()
                // The free server sleeps between messages. If every phone reports when the hour strikes,
                // it wakes once an hour, however many phones there are.
                val live = s.sources.filter { it.name !in offline }.map { it.id }.toSet()
                val report = settings.cameras.map { CameraReport(it.id, it.name, it.id in live, !it.off) }
                val current = "${(t / settings.heartbeatSeconds).toLong()} $report"
                if (ok && settings.server() != null && current != beat) {
                    val phoneNow = phoneStatus(this)
                    ok = uplink.heartbeat(PhoneReport(report, phoneNow.percent, phoneNow.plugged, phoneNow.temperature))
                    if (ok) beat = current
                }
                if (ok) cameraPhotos(s)
                wait = if (ok || uplink.state == SendState.NOT_SET_UP) 2000L else minOf(60_000L, wait * 2)
                Status.server = uplink.state
                Status.waiting = uplink.waitingCount()
                if (SystemClock.elapsedRealtime() - s.lastLoop > 120_000) { // detection hangs: only a fresh start helps
                    Log.e(TAG, "Detection hangs, restarting")
                    Process.killProcess(Process.myPid())
                }
                synchronized(wake) { wake.wait(wait) }
            } catch (_: InterruptedException) {
                return
            } catch (e: Exception) { // this thread must outlive any surprise
                Log.e(TAG, "Uplink problem", e)
                wait = 30_000L
                try { Thread.sleep(wait) } catch (_: InterruptedException) { return }
            }
        }
    }

    /** One picture of each camera a day, so the owner sees in the owner's app what it sees. */
    private fun cameraPhotos(s: Session) {
        if (settings.server() == null) return
        val day = System.currentTimeMillis() - 24 * 3600_000L
        for (c in s.sources) if (settings.photoSent(c.id) < day && c.state == CameraState.LIVE) s.photoWanted += c.id
        for ((id, photo) in s.photos) {
            settings.photoSent(id, if (uplink.cameraPhoto(id, photo)) System.currentTimeMillis() else day + 600_000) // failed: again in ten minutes
            s.photos.remove(id)
        }
    }

    private fun notification(): Notification = NotificationCompat.Builder(this, CHANNEL_RUNNING)
        .setSmallIcon(R.drawable.ic_eye)
        .setContentTitle(if (settings.loadTest) "WatchDog test is running" else "WatchDog is watching")
        .setContentText(settings.siteName)
        .setOngoing(true)
        .setContentIntent(open(this))
        .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
        .build()

    companion object {
        const val TAG = "WatchDog"
        const val ACTION_RELOAD = "reload"
        const val OFFLINE_SECONDS = 600
        private const val CHANNEL_RUNNING = "running"
        private const val CHANNEL_ALERTS = "alerts"
        private const val ID_RUNNING = 1
        private const val ID_ALERT = 2
        private const val ID_TAP = 3

        fun start(context: Context, reload: Boolean = false) {
            val i = Intent(context, GuardService::class.java)
            if (reload) i.action = ACTION_RELOAD
            ContextCompat.startForegroundService(context, i)
        }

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
        fun scheduleCheck(context: Context) = context.getSystemService(AlarmManager::class.java).setAndAllowWhileIdle(
            AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + 10 * 60_000L, checkIntent(context),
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
        if (!Settings(context).on) return
        GuardService.scheduleCheck(context)
        try {
            GuardService.start(context)
        } catch (e: RuntimeException) { // battery saving is still on for WatchDog, so Android said no
            Log.e(GuardService.TAG, "Could not restart: ${e.javaClass.simpleName}")
        }
    }
}
