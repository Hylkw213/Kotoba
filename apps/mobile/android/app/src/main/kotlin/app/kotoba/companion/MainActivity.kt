package app.kotoba.companion

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.UiModeManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.provider.OpenableColumns
import android.view.WindowManager
import com.ryanheise.audioservice.AudioServiceActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.lang.ref.WeakReference
import kotlin.concurrent.thread

class MainActivity : AudioServiceActivity() {
    private var notifyId = 1000
    private var shareChannel: MethodChannel? = null
    private val main = Handler(Looper.getMainLooper())
    private var networkChannel: MethodChannel? = null
    private var netCallback: ConnectivityManager.NetworkCallback? = null
    private var smallWindow: SmallWindow? = null

    // Set while Android blocks this app's network (battery saver / data saver
    // in the background); the default network then looks gone to us.
    @Volatile private var netBlocked = false

    // True when the default network can reach a LAN computer (Wi-Fi,
    // Ethernet or a VPN over one); cellular-only or no network is false.
    private fun lanUp(): Boolean {
        if (netBlocked) return false
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
    }

    private fun watchNetwork(messenger: io.flutter.plugin.common.BinaryMessenger) {
        val ch = MethodChannel(messenger, "app.kotoba.companion/network")
        networkChannel = ch
        ch.setMethodCallHandler { call, result ->
            when (call.method) {
                "current" -> result.success(lanUp())
                else -> result.notImplemented()
            }
        }
        val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        netCallback?.let { try { cm.unregisterNetworkCallback(it) } catch (_: Exception) {} }
        val cb = object : ConnectivityManager.NetworkCallback() {
            private fun push() = main.post { networkChannel?.invokeMethod("onNetwork", lanUp()) }
            override fun onAvailable(network: Network) { push() }
            override fun onLost(network: Network) { netBlocked = false; push() }
            // The block ending (app back in the foreground) fires only this,
            // not onAvailable: without it the app would stay "offline".
            override fun onBlockedStatusChanged(network: Network, blocked: Boolean) {
                netBlocked = blocked
                push()
            }
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) { push() }
        }
        netCallback = cb
        netBlocked = false
        try {
            cm.registerDefaultNetworkCallback(cb)
        } catch (_: Exception) {
        }
    }

    // The name the user gave the phone ("Hylkw's A72"), else the model.
    private fun deviceName(): String {
        for (key in listOf("device_name", "bluetooth_name")) {
            try {
                val n = Settings.Global.getString(contentResolver, key)
                    ?: Settings.Secure.getString(contentResolver, key)
                if (!n.isNullOrBlank()) return n.trim()
            } catch (_: Exception) {
            }
        }
        return android.os.Build.MODEL
    }

    override fun onDestroy() {
        netCallback?.let {
            try {
                (getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).unregisterNetworkCallback(it)
            } catch (_: Exception) {
            }
        }
        netCallback = null
        smallWindow?.dispose()
        smallWindow = null
        super.onDestroy()
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        smallWindow?.onUserLeaveHint()
    }

    override fun onPictureInPictureModeChanged(small: Boolean, newConfig: Configuration) {
        super.onPictureInPictureModeChanged(small, newConfig)
        smallWindow?.onModeChanged(small)
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        val messenger = flutterEngine.dartExecutor.binaryMessenger
        watchNetwork(messenger)
        smallWindow?.dispose()
        smallWindow = SmallWindow(this, messenger)
        PhoneVoice.attach(applicationContext, messenger)
        MethodChannel(messenger, "app.kotoba.companion/platform")
            .setMethodCallHandler { call, result ->
                when (call.method) {
                    "deviceName" -> result.success(deviceName())
                    "openAppSettings" -> {
                        startActivity(
                            Intent(
                                Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                Uri.fromParts("package", packageName, null)
                            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        )
                        result.success(true)
                    }
                    "openUrl" -> {
                        val url = Uri.parse(call.argument<String>("url") ?: "")
                        result.success(
                            url.scheme == "https" && try {
                                startActivity(Intent(Intent.ACTION_VIEW, url).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                                true
                            } catch (_: Exception) {
                                false // no browser
                            }
                        )
                    }
                    "notify" -> {
                        notifyReceived(call.argument<String>("title") ?: "Kotoba", call.argument<String>("body") ?: "")
                        result.success(true)
                    }
                    "isIgnoringBatteryOptimizations" -> result.success(
                        (getSystemService(Context.POWER_SERVICE) as PowerManager)
                            .isIgnoringBatteryOptimizations(packageName)
                    )
                    "requestIgnoreBatteryOptimizations" -> result.success(requestIgnoreBattery())
                    // While reading along: the screen stays on (this window
                    // only; Android drops it when the app is left).
                    "keepScreenOn" -> {
                        if (call.argument<Boolean>("on") == true) {
                            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                        } else {
                            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                        }
                        result.success(true)
                    }
                    "nightMode" -> {
                        setNightMode(call.argument<String>("mode"))
                        result.success(true)
                    }
                    else -> result.notImplemented()
                }
            }
        // Share target: Dart calls "ready" once its handler is installed and
        // gets everything received so far; later shares arrive as "onShared".
        if (readyEngine?.get() !== flutterEngine) {
            readyEngine = WeakReference(flutterEngine)
            dartReady = false
        }
        shareChannel = MethodChannel(messenger, "app.kotoba.companion/share").also { ch ->
            ch.setMethodCallHandler { call, result ->
                when (call.method) {
                    "ready" -> {
                        dartReady = true
                        val out = pending.toList()
                        pending.clear()
                        result.success(out)
                    }
                    else -> result.notImplemented()
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        matchWindowToTheme()
        // Not when Android brings the app back from Recents: that repeats the
        // intent it was first started with.
        val fromRecents = intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        if (savedInstanceState == null && !fromRecents) handleFiles(intent)
    }

    // Android 12+ remembers the app's own light or dark mode, also for the
    // window it shows before the app runs. AUTO follows the phone.
    private fun setNightMode(mode: String?) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return
        (getSystemService(Context.UI_MODE_SERVICE) as UiModeManager).setApplicationNightMode(
            when (mode) {
                "light" -> UiModeManager.MODE_NIGHT_NO
                "dark" -> UiModeManager.MODE_NIGHT_YES
                else -> UiModeManager.MODE_NIGHT_AUTO
            }
        )
    }

    // With a theme chosen in the app, the window behind Flutter's first frame
    // has that theme's background (reading_settings.dart, kotoba_theme.dart).
    private fun matchWindowToTheme() {
        val mode = getSharedPreferences("FlutterSharedPreferences", Context.MODE_PRIVATE)
            .getString("flutter.theme_mode", null)
        val color = when (mode) {
            "light" -> "#FFFFFF"
            "dark" -> "#1E1E1E"
            else -> return
        }
        window.setBackgroundDrawable(ColorDrawable(Color.parseColor(color)))
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleFiles(intent)
    }

    @Suppress("DEPRECATION")
    private fun handleFiles(intent: Intent?) {
        if (intent == null) return
        val uris = ArrayList<Uri>()
        when (intent.action) {
            Intent.ACTION_VIEW -> intent.data?.let { uris.add(it) }
            Intent.ACTION_SEND -> intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)?.let { uris.add(it) }
            Intent.ACTION_SEND_MULTIPLE ->
                intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)?.let { uris.addAll(it) }
            else -> return
        }
        val mime = intent.type
        setIntent(Intent()) // do not re-handle on recreation
        if (uris.isEmpty()) return deliver(listOf(mapOf("error" to "text")))
        // Copy off the main thread (books can be large); content URI grants
        // are only guaranteed while the activity lives.
        thread {
            val out = mutableListOf<Map<String, String?>>()
            for (u in uris) {
                try {
                    out.add(copyToCache(u, mime))
                } catch (_: TooLarge) {
                    out.add(mapOf("error" to "size", "name" to nameOf(u)))
                } catch (_: Exception) {
                    out.add(mapOf("error" to "unreadable", "name" to nameOf(u)))
                }
            }
            main.post { deliver(out) }
        }
    }

    private fun deliver(files: List<Map<String, String?>>) {
        if (files.isEmpty()) return
        val ch = shareChannel
        if (dartReady && ch != null) ch.invokeMethod("onShared", files) else pending.addAll(files)
    }

    private fun nameOf(uri: Uri): String? {
        try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                if (it.moveToFirst()) it.getString(0)?.let { name -> return name }
            }
        } catch (_: Exception) {
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }

    private class TooLarge : java.io.IOException()

    private fun copyToCache(uri: Uri, mime: String?): Map<String, String?> {
        // Only content:// URIs: file:// (or anything else) could point at the
        // app's own private files.
        if (uri.scheme != "content") throw SecurityException("unsupported uri scheme")
        val fname = (nameOf(uri) ?: "shared").replace('/', '_')
        val dir = File(cacheDir, "shared").apply { mkdirs() }
        val dest = File(dir, "${System.nanoTime()}-$fname")
        try {
            contentResolver.openInputStream(uri)!!.use { ins ->
                dest.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    var total = 0L
                    while (true) {
                        val n = ins.read(buf)
                        if (n < 0) break
                        total += n
                        if (total > MAX_SHARE_BYTES) throw TooLarge()
                        out.write(buf, 0, n)
                    }
                }
            }
        } catch (e: Exception) {
            dest.delete()
            throw e
        }
        return mapOf("path" to dest.absolutePath, "name" to fname, "mime" to (contentResolver.getType(uri) ?: mime))
    }

    companion object {
        private const val MAX_SHARE_BYTES = 1L shl 30 // 1 GiB

        // Per process, like the Dart side: the Flutter engine outlives this
        // activity (audio_service keeps it), and Dart says "ready" only once.
        // Main thread only.
        private var dartReady = false
        private var readyEngine: WeakReference<FlutterEngine>? = null
        private val pending = mutableListOf<Map<String, String?>>()
    }

    // Shows Android's "allow this app to run in the background" dialog; if
    // that can't be launched, the battery optimization settings list.
    private fun requestIgnoreBattery(): Boolean {
        val direct = Intent(
            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
            Uri.parse("package:$packageName")
        )
        val fallback = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        for (i in listOf(direct, fallback)) {
            try {
                startActivity(i)
                return true
            } catch (_: Exception) {
            }
        }
        return false
    }

    // "<title> received from <desktop>" when an inbox download finishes.
    private fun notifyReceived(title: String, body: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(
            NotificationChannel("kotoba_received", "Received books", NotificationManager.IMPORTANCE_DEFAULT)
        )
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val n = Notification.Builder(this, "kotoba_received")
            .setSmallIcon(applicationInfo.icon)
            .setContentTitle(title)
            .setContentText(body)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        try {
            nm.notify(notifyId++, n)
        } catch (_: SecurityException) {
        }
    }
}
