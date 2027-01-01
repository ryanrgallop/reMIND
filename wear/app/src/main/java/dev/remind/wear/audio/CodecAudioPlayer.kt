package dev.remind.wear.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Handler
import android.os.Looper
import android.util.Log
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs
import kotlin.math.sin

class CodecAudioPlayer(private val context: Context) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val lock = Any()
    private val meterExecutor = Executors.newSingleThreadScheduledExecutor()
    private var mediaPlayer: MediaPlayer? = null
    private var fallbackMeter: ScheduledFuture<*>? = null
    private var completionWatchdog: Runnable? = null
    private var focusRequest: AudioFocusRequest? = null
    private var activeFile: File? = null

    fun play(
        audioFile: File,
        onAmplitude: (Float) -> Unit,
        onCompleted: () -> Unit,
        onError: (String) -> Unit,
        onProgress: (Float) -> Unit = {},
    ) {
        // MediaPlayer binds its internal EventHandler to the creating thread's Looper.
        // Always construct and control it on the main Looper so OnCompletionListener
        // never gets dropped when called from a short-lived GMS WearableListenerService thread.
        mainHandler.post {
            playOnMainThread(audioFile, onAmplitude, onCompleted, onError, onProgress)
        }
    }

    private fun playOnMainThread(
        audioFile: File,
        onAmplitude: (Float) -> Unit,
        onCompleted: () -> Unit,
        onError: (String) -> Unit,
        onProgress: (Float) -> Unit,
    ) {
        cleanupPlaybackOnMain(deleteFile = true)
        if (!audioFile.isFile || audioFile.length() <= 0L) {
            onError("Reply audio unavailable")
            return
        }
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANT)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        requestFocus(attrs)

        val finished = AtomicBoolean(false)
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(attrs)
            player.setDataSource(audioFile.absolutePath)
            player.setOnCompletionListener {
                if (!finished.compareAndSet(false, true)) return@setOnCompletionListener
                Log.i(TAG, "MediaPlayer onCompletion fired")
                cleanupPlaybackOnMain(deleteFile = true)
                onAmplitude(0f)
                onCompleted()
            }
            player.setOnErrorListener { _, what, extra ->
                if (!finished.compareAndSet(false, true)) return@setOnErrorListener true
                Log.w(TAG, "MediaPlayer error what=$what extra=$extra")
                cleanupPlaybackOnMain(deleteFile = true)
                onAmplitude(0f)
                onError("Audio playback failed")
                true
            }
            player.prepare()
            val durationMs = player.duration.coerceIn(500, 180_000).toLong()
            synchronized(lock) {
                mediaPlayer = player
                activeFile = audioFile
            }
            startCadenceMeter(durationMs, onAmplitude, onProgress)
            val watchdog = Runnable {
                if (!finished.compareAndSet(false, true)) return@Runnable
                Log.w(TAG, "MediaPlayer completion watchdog fired after ${durationMs}ms")
                cleanupPlaybackOnMain(deleteFile = true)
                onAmplitude(0f)
                onCompleted()
            }
            synchronized(lock) { completionWatchdog = watchdog }
            mainHandler.postDelayed(watchdog, durationMs + 1_200L)
            player.start()
            Log.i(TAG, "MediaPlayer started (bytes=${audioFile.length()} durationMs=$durationMs)")
        } catch (t: Throwable) {
            Log.e(TAG, "Unable to play TTS audio: ${t.message}", t)
            try {
                player.release()
            } catch (_: Throwable) {
            }
            audioFile.delete()
            abandonFocus()
            if (finished.compareAndSet(false, true)) {
                onError("Unable to play voice reply")
            }
        }
    }

    fun stop() {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            cleanupPlaybackOnMain(deleteFile = true)
        } else {
            mainHandler.post { cleanupPlaybackOnMain(deleteFile = true) }
        }
    }

    private fun startCadenceMeter(
        durationMs: Long,
        onAmplitude: (Float) -> Unit,
        onProgress: (Float) -> Unit,
    ) {
        var tick = 0
        val safeDuration = durationMs.coerceAtLeast(1L).toFloat()
        val scheduled = meterExecutor.scheduleAtFixedRate(
            {
                val posMs = synchronized(lock) {
                    try {
                        val p = mediaPlayer
                        if (p != null && p.isPlaying) p.currentPosition else -1
                    } catch (_: Throwable) {
                        -1
                    }
                }
                if (posMs < 0) return@scheduleAtFixedRate
                tick++
                val t = tick * 0.28
                val envelope = (0.32 + 0.34 * abs(sin(t)) + 0.22 * abs(sin(t * 2.3 + 0.7))).toFloat()
                onAmplitude(envelope.coerceIn(0.08f, 0.95f))
                onProgress((posMs.toFloat() / safeDuration).coerceIn(0f, 1f))
            },
            0L,
            65L,
            TimeUnit.MILLISECONDS,
        )
        synchronized(lock) { fallbackMeter = scheduled }
    }

    private fun cleanupPlaybackOnMain(deleteFile: Boolean) {
        val oldPlayer: MediaPlayer?
        val oldMeter: ScheduledFuture<*>?
        val oldWatchdog: Runnable?
        val oldFile: File?
        synchronized(lock) {
            oldPlayer = mediaPlayer
            mediaPlayer = null
            oldMeter = fallbackMeter
            fallbackMeter = null
            oldWatchdog = completionWatchdog
            completionWatchdog = null
            oldFile = activeFile
            activeFile = null
        }
        oldWatchdog?.let { mainHandler.removeCallbacks(it) }
        oldMeter?.cancel(false)
        try {
            if (oldPlayer?.isPlaying == true) {
                oldPlayer.stop()
            }
        } catch (_: Throwable) {
        }
        try {
            oldPlayer?.release()
        } catch (_: Throwable) {
        }
        if (deleteFile) {
            oldFile?.delete()
        }
        abandonFocus()
    }

    private fun requestFocus(attrs: AudioAttributes) {
        try {
            val am = context.getSystemService(AudioManager::class.java)
            val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(attrs)
                .build()
            focusRequest = req
            am.requestAudioFocus(req)
        } catch (_: Throwable) {
        }
    }

    private fun abandonFocus() {
        try {
            val req = focusRequest ?: return
            focusRequest = null
            context.getSystemService(AudioManager::class.java).abandonAudioFocusRequest(req)
        } catch (_: Throwable) {
        }
    }

    companion object {
        private const val TAG = "RemindCodecPlayer"
    }
}
