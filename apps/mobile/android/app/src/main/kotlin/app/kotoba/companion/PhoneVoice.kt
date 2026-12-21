package app.kotoba.companion

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.util.Locale
import java.util.MissingResourceException

/**
 * Android's own text-to-speech for the phone voice: lists the installed
 * voices and writes a sentence to a WAV file, with the place of each word
 * where the engine reports it. Playing the files is the normal player's job.
 *
 * One engine for the whole process and no link to the activity: a book goes
 * on being read with the screen off and the activity gone.
 */
object PhoneVoice {
    private const val CHANNEL = "app.kotoba.companion/tts"
    private val main = Handler(Looper.getMainLooper())
    private lateinit var context: Context

    private var tts: TextToSpeech? = null
    private var ready = false
    private val waiting = mutableListOf<(TextToSpeech?) -> Unit>()

    private class Job(val result: MethodChannel.Result) {
        val ranges = ArrayList<Int>()
    }

    /** Sentences being written, by utterance id. Main thread only. */
    private val jobs = HashMap<String, Job>()

    fun attach(appContext: Context, messenger: BinaryMessenger) {
        context = appContext
        MethodChannel(messenger, CHANNEL).setMethodCallHandler { call, result ->
            when (call.method) {
                "voices" -> engine { result.success(describe(it)) }
                "synthesize" -> synthesize(
                    id = call.argument<String>("id")!!,
                    text = call.argument<String>("text")!!,
                    voice = call.argument<String>("voice")!!,
                    path = call.argument<String>("path")!!,
                    result = result
                )
                // After an engine stopped answering: the next call starts it again.
                "reset" -> {
                    reset()
                    result.success(null)
                }
                "openSettings" -> result.success(openSettings())
                else -> result.notImplemented()
            }
        }
    }

    /** Runs [use] with the engine once it is up; null when the phone has none. */
    private fun engine(use: (TextToSpeech?) -> Unit) {
        if (ready) return use(tts)
        waiting.add(use)
        if (tts != null) return
        var made: TextToSpeech? = null
        made = TextToSpeech(context) { status ->
            // Also called from the constructor itself when there is no engine.
            main.post {
                if (made != null && made !== tts) return@post // replaced meanwhile
                if (status == TextToSpeech.SUCCESS) {
                    ready = true
                    tts?.setOnUtteranceProgressListener(listener)
                } else {
                    tts?.shutdown()
                    tts = null
                }
                val all = waiting.toList()
                waiting.clear()
                all.forEach { it(tts) }
            }
        }
        tts = made
    }

    private fun reset() {
        val old = tts
        tts = null
        ready = false
        val lost = jobs.values.toList()
        jobs.clear()
        lost.forEach { it.result.error("failed", "engine restarted", null) }
        val all = waiting.toList()
        waiting.clear()
        all.forEach { it(null) }
        try {
            old?.shutdown()
        } catch (_: Exception) {
        }
    }

    /**
     * Samsung's engine names its locales with three letters ("eng", "GBR").
     * Books have "en-GB", and toLanguageTag() drops a three-letter country.
     */
    private fun twoLetter(l: Locale): Locale {
        fun iso3(get: () -> String) = try { get() } catch (_: MissingResourceException) { null }
        val language = if (l.language.length != 3) l.language else
            Locale.getISOLanguages().firstOrNull { c ->
                c.length == 2 && iso3 { Locale(c).isO3Language } == l.language.lowercase(Locale.ROOT)
            }
        val country = if (l.country.length != 3) l.country else
            Locale.getISOCountries().firstOrNull { c ->
                iso3 { Locale("", c).isO3Country } == l.country.uppercase(Locale.ROOT)
            }
        if (language == l.language && country == l.country) return l
        return Locale(language ?: l.language, country ?: "")
    }

    private fun describe(t: TextToSpeech?): Map<String, Any?> {
        if (t == null) return mapOf("engine" to null, "voices" to emptyList<Any>())
        val voices = try {
            t.voices ?: emptySet<Voice>()
        } catch (_: Exception) {
            emptySet() // some engines throw here
        }
        return mapOf(
            "engine" to t.defaultEngine,
            "default" to try { t.defaultVoice?.name } catch (_: Exception) { null },
            "voices" to voices.filterNotNull().map { v ->
                val locale = twoLetter(v.locale)
                mapOf(
                    "id" to v.name,
                    "language" to locale.toLanguageTag(),
                    "label" to locale.displayName,
                    "quality" to v.quality,
                    "network" to v.isNetworkConnectionRequired,
                    "installed" to
                        (v.features?.contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED) != true)
                )
            }
        )
    }

    private fun synthesize(id: String, text: String, voice: String, path: String, result: MethodChannel.Result) =
        engine { t ->
            if (t == null) {
                result.error("no_engine", "no text-to-speech engine", null)
                return@engine
            }
            try {
                // The voice is taken when the sentence is queued, so a sample
                // in another voice never changes the book's.
                if (t.voice?.name != voice) {
                    val v = t.voices?.firstOrNull { it?.name == voice }
                    if (v == null) {
                        result.error("no_voice", "voice $voice is gone", null)
                        return@engine
                    }
                    // Never a voice that sends the text to a server.
                    if (v.isNetworkConnectionRequired) {
                        result.error("no_voice", "voice $voice needs a connection", null)
                        return@engine
                    }
                    if (t.setVoice(v) != TextToSpeech.SUCCESS) {
                        result.error("no_voice", "voice $voice was refused", null)
                        return@engine
                    }
                }
                jobs[id] = Job(result)
                if (t.synthesizeToFile(text, Bundle(), File(path), id) != TextToSpeech.SUCCESS) {
                    jobs.remove(id)
                    result.error("failed", "the engine refused the text", null)
                }
            } catch (e: Exception) {
                jobs.remove(id)
                result.error("failed", e.toString(), null)
            }
        }

    /** Called on a binder thread. */
    private val listener = object : UtteranceProgressListener() {
        override fun onStart(id: String) {}

        override fun onRangeStart(id: String, start: Int, end: Int, frame: Int) {
            main.post { jobs[id]?.ranges?.run { add(start); add(end); add(frame) } }
        }

        override fun onDone(id: String) {
            main.post { jobs.remove(id)?.let { it.result.success(it.ranges) } }
        }

        @Deprecated("Deprecated in Java")
        override fun onError(id: String) = onError(id, TextToSpeech.ERROR)

        override fun onError(id: String, code: Int) {
            main.post { jobs.remove(id)?.result?.error("failed", "engine error $code", null) }
        }

        override fun onStop(id: String, interrupted: Boolean) {
            main.post { jobs.remove(id)?.result?.error("failed", "stopped", null) }
        }
    }

    /** Android's text-to-speech settings (no public constant), else Settings. */
    private fun openSettings(): Boolean {
        for (action in listOf("com.android.settings.TTS_SETTINGS", Settings.ACTION_SETTINGS)) {
            try {
                context.startActivity(Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                return true
            } catch (_: Exception) {
            }
        }
        return false
    }
}
