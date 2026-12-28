package dev.remind.wear.audio

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.audiofx.Visualizer
import android.util.Log
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.sin
import kotlin.math.sqrt

class CodecAudioPlayer(private val context: Context) {
    private val lock = Any()
    private val meterExecutor = Executors.newSingleThreadScheduledExecutor()
    private var mediaPlayer: MediaPlayer? = null
    private var visualizer: Visualizer? = null
    private var fallbackMeter: ScheduledFuture<*>? = null
    private var focusRequest: AudioFocusRequest? = null
    private var activeFile: File? = null

    fun play(
        audioFile: File,
        onAmplitude: (Float) -> Unit,
        onCompleted: () -> Unit,
        onError: (String) -> Unit,
    ) {
        stop()
        if (!audioFile.isFile || audioFile.length() <= 0L) {
            onError("Reply audio unavailable")
            return
        }
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANT)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        requestFocus(attrs)

        val player = MediaPlayer()
        try {
            player.setAudioAttributes(attrs)
            player.setDataSource(audioFile.absolutePath)
            player.setOnCompletionListener {
                cleanupPlayback(deleteFile = true)
                onAmplitude(0f)
                onCompleted()
            }
            player.setOnErrorListener { _, what, extra ->
                Log.w(TAG, "MediaPlayer error what=$what extra=$extra")
                cleanupPlayback(deleteFile = true)
                onAmplitude(0f)
                onError("Audio playback failed")
                true
            }
            player.prepare()
            synchronized(lock) {
                mediaPlayer = player
                activeFile = audioFile
            }
            attachAmplitudeMeter(player, onAmplitude)
            player.start()
        } catch (t: Throwable) {
            Log.e(TAG, "Unable to play TTS audio: ${t.message}", t)
            try {
                player.release()
            } catch (_: Throwable) {
            }
            audioFile.delete()
            abandonFocus()
            onError("Unable to play voice reply")
        }
    }

    fun stop() {
        cleanupPlayback(deleteFile = true)
    }

    private fun attachAmplitudeMeter(player: MediaPlayer, onAmplitude: (Float) -> Unit) {
        val attachedVisualizer = try {
            val sessionId = player.audioSessionId
            if (sessionId != 0) {
                val range = Visualizer.getCaptureSizeRange()
                Visualizer(sessionId).apply {
                    captureSize = range[0]
                    setDataCaptureListener(
                        object : Visualizer.OnDataCaptureListener {
                            override fun onWaveFormDataCapture(
                                v: Visualizer?,
                                waveform: ByteArray?,
                                samplingRate: Int,
                            ) {
                                if (waveform == null || waveform.isEmpty()) return
                                var sumSq = 0.0
                                for (b in waveform) {
                                    val centered = ((b.toInt() and 0xFF) - 128) / 128.0
                                    sumSq += centered * centered
                                }
                                val level = (sqrt(sumSq / waveform.size) * 3.2).toFloat().coerceIn(0f, 1f)
                                onAmplitude(level)
                            }

                            override fun onFftDataCapture(
                                v: Visualizer?,
                                fft: ByteArray?,
                                samplingRate: Int,
                            ) = Unit
                        },
                        Visualizer.getMaxCaptureRate() / 2,
                        true,
                        false,
                    )
                    enabled = true
                }
            } else {
                null
            }
        } catch (t: Throwable) {
            Log.d(TAG, "Visualizer unavailable, using cadence fallback meter: ${t.message}")
            null
        }

        if (attachedVisualizer != null) {
            synchronized(lock) { visualizer = attachedVisualizer }
            return
        }

        var tick = 0
        val scheduled = meterExecutor.scheduleAtFixedRate(
            {
                val playing = synchronized(lock) {
                    try {
                        mediaPlayer?.isPlaying == true
                    } catch (_: Throwable) {
                        false
                    }
                }
                if (!playing) return@scheduleAtFixedRate
                tick++
                val t = tick * 0.28
                val envelope = (0.32 + 0.34 * abs(sin(t)) + 0.22 * abs(sin(t * 2.3 + 0.7))).toFloat()
                onAmplitude(envelope.coerceIn(0.08f, 0.95f))
            },
            0L,
            65L,
            TimeUnit.MILLISECONDS,
        )
        synchronized(lock) { fallbackMeter = scheduled }
    }

    private fun cleanupPlayback(deleteFile: Boolean) {
        val oldPlayer: MediaPlayer?
        val oldVis: Visualizer?
        val oldMeter: ScheduledFuture<*>?
        val oldFile: File?
        synchronized(lock) {
            oldPlayer = mediaPlayer
            mediaPlayer = null
            oldVis = visualizer
            visualizer = null
            oldMeter = fallbackMeter
            fallbackMeter = null
            oldFile = activeFile
            activeFile = null
        }
        oldMeter?.cancel(false)
        try {
            oldVis?.enabled = false
            oldVis?.release()
        } catch (_: Throwable) {
        }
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
