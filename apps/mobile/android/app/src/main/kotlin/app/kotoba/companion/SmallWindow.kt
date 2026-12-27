package app.kotoba.companion

import android.app.Activity
import android.app.PendingIntent
import android.app.PictureInPictureParams
import android.app.RemoteAction
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.Icon
import android.os.Build
import android.util.Rational
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodChannel
import java.lang.ref.WeakReference

/**
 * Picture-in-picture: leaving the app while a book plays with its text open
 * shrinks it to a small floating window. Dart decides when ("update") and
 * draws the small layout ("onMode"); the buttons Android shows over the
 * window come back as "onAction".
 */
class SmallWindow(private val activity: Activity, messenger: BinaryMessenger) {
    private val supported =
        activity.packageManager.hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)
    private val channel = MethodChannel(messenger, "app.kotoba.companion/small_window")

    init {
        current = this
        if (lastMessenger?.get() !== messenger) {
            // A new Dart, with no player open yet: what the one before it asked
            // for would make an empty window.
            lastMessenger = WeakReference(messenger)
            auto = false
            playing = false
        }
        channel.setMethodCallHandler { call, result ->
            when (call.method) {
                "update" -> {
                    auto = call.argument<Boolean>("auto") == true
                    playing = call.argument<Boolean>("playing") == true
                    apply()
                    result.success(supported)
                }
                else -> result.notImplemented()
            }
        }
        apply()
        onModeChanged(activity.isInPictureInPictureMode)
    }

    private fun action(id: String, icon: Int, label: String): RemoteAction {
        val intent = Intent(activity, SmallWindowReceiver::class.java).setAction(id)
        return RemoteAction(
            Icon.createWithResource(activity, icon), label, label,
            PendingIntent.getBroadcast(activity, 0, intent, PendingIntent.FLAG_IMMUTABLE)
        )
    }

    private fun params(): PictureInPictureParams {
        val b = PictureInPictureParams.Builder()
            .setAspectRatio(Rational(4, 3))
            .setActions(
                // No skipping here: that is in the app's full player.
                listOf(
                    if (playing) action("pause", R.drawable.ic_pip_pause, "Pause")
                    else action("play", R.drawable.ic_pip_play, "Play")
                )
            )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            b.setAutoEnterEnabled(auto)
            // Text, not video: redraw on resize rather than stretch.
            b.setSeamlessResizeEnabled(false)
        }
        return b.build()
    }

    private fun apply() {
        if (!supported) return
        try {
            activity.setPictureInPictureParams(params())
        } catch (_: Exception) {
        }
    }

    /** Before Android 12 the app has to ask for the window itself. */
    fun onUserLeaveHint() {
        if (!supported || !auto || Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) return
        try {
            activity.enterPictureInPictureMode(params())
        } catch (_: Exception) {
            // Turned off for Kotoba in Android's settings.
        }
    }

    fun onModeChanged(small: Boolean) = channel.invokeMethod("onMode", small)

    fun dispose() {
        // A newer activity may already have taken the channel over.
        if (current !== this) return
        channel.setMethodCallHandler(null)
        current = null
    }

    companion object {
        private var current: SmallWindow? = null

        // What Dart last asked for. Kept here, not per activity: the Flutter
        // engine (audio_service's) outlives the activity, so Dart does not
        // repeat itself when Android makes a new one.
        private var auto = false
        private var playing = false
        private var lastMessenger: WeakReference<BinaryMessenger>? = null

        fun onAction(id: String) {
            current?.channel?.invokeMethod("onAction", id)
        }
    }
}

/** The small window's buttons (not exported: only our own PendingIntents). */
class SmallWindowReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        intent.action?.let { SmallWindow.onAction(it) }
    }
}
