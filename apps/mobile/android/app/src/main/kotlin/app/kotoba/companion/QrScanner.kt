package app.kotoba.companion

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.util.Size
import android.view.View
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.lifecycle.LifecycleOwner
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugin.common.StandardMessageCodec
import io.flutter.plugin.platform.PlatformView
import io.flutter.plugin.platform.PlatformViewFactory
import java.lang.ref.WeakReference
import java.util.concurrent.Executors

/**
 * The camera view that reads the pairing code (lib/widgets/qr_scanner.dart):
 * AndroidX's camera and [QrReader]. Not Google's ML Kit, which reports how it
 * is used to Google.
 */
object QrScanner {
    private const val NAME = "app.kotoba.companion/scanner"
    private const val REQUEST = 4780
    private var activity = WeakReference<MainActivity>(null)
    private var engine = WeakReference<FlutterEngine>(null)
    private val asking = mutableListOf<(Boolean) -> Unit>()
    private var askedBy = WeakReference<MainActivity>(null)
    private val open = mutableSetOf<Scanner>()

    /**
     * The engine, and with it an open scanner, can outlive an activity: Android
     * closes one in the background when it needs the memory. The camera stops
     * with the activity, so it starts again for the new one.
     */
    fun attach(activity: MainActivity, engine: FlutterEngine) {
        val another = this.activity.get() !== activity
        this.activity = WeakReference(activity)
        if (another) open.toList().forEach { it.resume() }
        if (this.engine.get() === engine) return
        this.engine = WeakReference(engine)
        val messenger = engine.dartExecutor.binaryMessenger
        MethodChannel(messenger, NAME).setMethodCallHandler { call, result ->
            when (call.method) {
                "allowed" -> result.success(this.activity.get()?.let { allowed(it) } ?: false)
                else -> result.notImplemented()
            }
        }
        engine.platformViewsController.registry.registerViewFactory(
            NAME,
            object : PlatformViewFactory(StandardMessageCodec.INSTANCE) {
                override fun create(context: Context, id: Int, args: Any?): PlatformView =
                    Scanner(context, MethodChannel(messenger, "${NAME}_$id"))
            }
        )
    }

    fun onPermissionResult(requestCode: Int) {
        if (requestCode != REQUEST) return
        val ok = activity.get()?.let { allowed(it) } ?: false
        val all = asking.toList()
        asking.clear()
        all.forEach { it(ok) }
    }

    private fun allowed(c: Context) =
        c.checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun ask(a: MainActivity, then: (Boolean) -> Unit) {
        if (allowed(a)) return then(true)
        asking.add(then)
        // Once per activity: the answer goes to it, or to its successor.
        if (asking.size > 1 && askedBy.get() === a) return
        askedBy = WeakReference(a)
        a.requestPermissions(arrayOf(Manifest.permission.CAMERA), REQUEST)
    }

    private class Scanner(context: Context, private val channel: MethodChannel) : PlatformView {
        private val main = Handler(Looper.getMainLooper())
        private val worker = Executors.newSingleThreadExecutor()
        private val reader = QrReader()
        private val preview = PreviewView(context).apply {
            // A TextureView: the other kind doesn't go inside Flutter's own.
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
            scaleType = PreviewView.ScaleType.FILL_CENTER
        }
        private var provider: ProcessCameraProvider? = null
        private var uses: Array<androidx.camera.core.UseCase> = emptyArray()
        private var disposed = false
        private var started = false

        init {
            open.add(this)
            // Dart calls "start" once it listens, so it misses nothing.
            channel.setMethodCallHandler { call, result ->
                if (call.method == "start") {
                    start()
                    result.success(null)
                } else {
                    result.notImplemented()
                }
            }
        }

        override fun getView(): View = preview

        /** For a new activity. Not while the question is still on screen. */
        fun resume() {
            if (started) start()
        }

        private fun start() {
            started = false
            val a = activity.get() ?: return failed("unavailable")
            ask(a) { ok ->
                if (disposed) return@ask
                if (!ok) return@ask failed("denied")
                started = true
                val coming = ProcessCameraProvider.getInstance(a.applicationContext)
                coming.addListener({
                    // Not for an activity that has gone since: see [resume].
                    if (!disposed && activity.get() === a) {
                        try {
                            bind(coming.get(), a)
                        } catch (_: Exception) {
                            failed("unavailable") // no camera, or it won't open
                        }
                    }
                }, a.mainExecutor)
            }
        }

        private fun bind(p: ProcessCameraProvider, owner: LifecycleOwner) {
            provider?.unbind(*uses)
            val show = Preview.Builder().build()
            show.surfaceProvider = preview.surfaceProvider
            val look = ImageAnalysis.Builder()
                .setResolutionSelector(
                    ResolutionSelector.Builder().setResolutionStrategy(
                        ResolutionStrategy(
                            Size(1280, 720),
                            ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER
                        )
                    ).build()
                )
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .build()
            look.setAnalyzer(worker) { it.use(::examine) }
            val camera = if (p.hasCamera(CameraSelector.DEFAULT_BACK_CAMERA)) {
                CameraSelector.DEFAULT_BACK_CAMERA
            } else {
                CameraSelector.DEFAULT_FRONT_CAMERA
            }
            p.bindToLifecycle(owner, camera, show, look)
            provider = p
            uses = arrayOf(show, look)
        }

        /** On [worker]. The first plane is the brightness, all a code needs. */
        private fun examine(image: ImageProxy) {
            val plane = image.planes[0]
            val luma = ByteArray(plane.buffer.remaining())
            plane.buffer.get(luma)
            val text = reader.read(luma, plane.rowStride, image.width, image.height) ?: return
            main.post { if (!disposed) channel.invokeMethod("code", text) }
        }

        private fun failed(why: String) = channel.invokeMethod("failed", why)

        override fun dispose() {
            disposed = true
            open.remove(this)
            channel.setMethodCallHandler(null)
            provider?.unbind(*uses)
            worker.shutdown()
        }
    }
}
