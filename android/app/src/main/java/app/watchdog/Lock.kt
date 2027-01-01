package app.watchdog

import android.Manifest
import android.app.Activity
import android.app.ActivityManager
import android.app.admin.DeviceAdminReceiver
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.UserManager
import android.util.Log

class AdminReceiver : DeviceAdminReceiver()

/** Android asks these two questions while it hands a reset phone to this app. */
class ProvisionActivity : Activity() {
    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        setResult(RESULT_OK, Intent().putExtra(DevicePolicyManager.EXTRA_PROVISIONING_MODE, DevicePolicyManager.PROVISIONING_MODE_FULLY_MANAGED_DEVICE))
        finish()
    }
}

/**
 * On a phone that was handed to WatchDog when it was new or reset ("device owner"), nobody can leave
 * or remove the app until the owner allows it in the owner's app. On any other phone Android does not
 * allow this; there a screen lock that only the owner knows does most of it.
 */
object Lock {
    private val RESTRICTIONS = listOf(
        UserManager.DISALLOW_SAFE_BOOT, UserManager.DISALLOW_FACTORY_RESET, UserManager.DISALLOW_ADD_USER, UserManager.DISALLOW_APPS_CONTROL, UserManager.DISALLOW_UNINSTALL_APPS,
    )

    private fun policy(c: Context) = c.getSystemService(DevicePolicyManager::class.java)
    fun possible(c: Context) = policy(c).isDeviceOwnerApp(c.packageName)
    private fun on(c: Context) = c.getSystemService(ActivityManager::class.java).lockTaskModeState == ActivityManager.LOCK_TASK_MODE_LOCKED
    fun active(c: Context) = possible(c) && on(c)

    /** Brings the phone in line with the owner's wish. Locking needs the app on the screen, opening does not. */
    fun update(c: Context, settings: Settings) {
        if (!possible(c)) return
        val want = settings.linked && settings.lock
        if (want == on(c)) return
        try {
            if (!want) release(c) else if (c is Activity) close(c)
        } catch (e: RuntimeException) {
            Log.w(GuardService.TAG, "Lock: ${e.javaClass.simpleName} ${e.message}")
        }
    }

    private fun close(a: Activity) {
        val p = policy(a)
        val me = ComponentName(a, AdminReceiver::class.java)
        RESTRICTIONS.forEach { p.addUserRestriction(me, it) }
        p.setUninstallBlocked(me, a.packageName, true)
        for (x in listOf(Manifest.permission.CAMERA) + if (Build.VERSION.SDK_INT >= 33) listOf(Manifest.permission.POST_NOTIFICATIONS) else emptyList()) {
            p.setPermissionGrantState(me, a.packageName, x, DevicePolicyManager.PERMISSION_GRANT_STATE_GRANTED)
        }
        if (Build.VERSION.SDK_INT >= 30) p.setUserControlDisabledPackages(me, listOf(a.packageName)) // no "Force stop"
        home(a, true)
        p.addPersistentPreferredActivity(
            me, IntentFilter(Intent.ACTION_MAIN).apply { addCategory(Intent.CATEGORY_HOME); addCategory(Intent.CATEGORY_DEFAULT) }, ComponentName(a.packageName, "app.watchdog.Home"),
        )
        // The settings app only for its Wi-Fi page, which we open when the phone has no network.
        p.setLockTaskPackages(me, arrayOf(a.packageName, "com.android.settings"))
        if (Build.VERSION.SDK_INT >= 28) p.setLockTaskFeatures(me, DevicePolicyManager.LOCK_TASK_FEATURE_SYSTEM_INFO or DevicePolicyManager.LOCK_TASK_FEATURE_KEYGUARD)
        a.startLockTask()
    }

    /** Also works when no page of the app is open. */
    private fun release(c: Context) {
        val p = policy(c)
        val me = ComponentName(c, AdminReceiver::class.java)
        p.setLockTaskPackages(me, emptyArray()) // this ends the lock
        p.clearPackagePersistentPreferredActivities(me, c.packageName)
        RESTRICTIONS.forEach { p.clearUserRestriction(me, it) }
        p.setUninstallBlocked(me, c.packageName, false)
        if (Build.VERSION.SDK_INT >= 30) p.setUserControlDisabledPackages(me, emptyList())
        home(c, false) // closes our page if it was opened as the home screen, so open it again
        c.applicationContext.startActivity(Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private fun home(c: Context, on: Boolean) = c.packageManager.setComponentEnabledSetting(
        ComponentName(c.packageName, "app.watchdog.Home"),
        if (on) PackageManager.COMPONENT_ENABLED_STATE_ENABLED else PackageManager.COMPONENT_ENABLED_STATE_DISABLED, PackageManager.DONT_KILL_APP,
    )
}
