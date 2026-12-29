package dev.remind.wear.audio

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaCodec
import android.media.MediaFormat
import android.media.MediaMuxer
import android.media.MediaRecorder
import android.util.Log
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.sqrt

data class RecordedUtterance(
    val file: File,
    val ext: String,
    val durationMs: Long,
)

enum class CodecVadDecision {
    CONTINUE,
    AUTO_SEND,
    NO_SPEECH_TIMEOUT,
}

/**
 * Lightweight on-watch RMS endpoint detector for hands-free VAD mode.
 * Adapts to ambient room noise before speech onset, requires sustained speech
 * (>=180 ms) before arming silence stop, and auto-sends after ~1.2 s of trailing silence.
 */
class CodecVadEndpointDetector(
    private val minSpeechMs: Long = 180L,
    private val trailingSilenceMs: Long = 1_200L,
    private val noSpeechTimeoutMs: Long = 8_000L,
    private val minTotalDurationMs: Long = 600L,
) {
    private var noiseFloor = 0.025f
    private var speechActiveMs = 0L
    private var speechDetected = false
    private var lastSpeechAtMs = 0L
    private var lastElapsedMs = 0L

    val hasDetectedSpeech: Boolean
        get() = speechDetected

    fun onFrame(amplitude: Float, elapsedMs: Long): CodecVadDecision {
        val dtMs = (elapsedMs - lastElapsedMs).coerceIn(0L, 500L)
        lastElapsedMs = elapsedMs

        val speechOnsetThreshold = maxOf(0.08f, noiseFloor * 2.4f + 0.03f)
        val speechContinueThreshold = maxOf(0.055f, noiseFloor * 1.7f + 0.02f)

        if (!speechDetected) {
            if (amplitude >= speechOnsetThreshold) {
                speechActiveMs += dtMs
                if (speechActiveMs >= minSpeechMs) {
                    speechDetected = true
                    lastSpeechAtMs = elapsedMs
                }
            } else {
                speechActiveMs = (speechActiveMs - dtMs).coerceAtLeast(0L)
                // Adapt ambient noise floor smoothly while waiting for speech onset.
                noiseFloor = (noiseFloor * 0.88f + amplitude.coerceIn(0f, 0.25f) * 0.12f)
                    .coerceIn(0.01f, 0.22f)
            }
            return if (!speechDetected && elapsedMs >= noSpeechTimeoutMs) {
                CodecVadDecision.NO_SPEECH_TIMEOUT
            } else {
                CodecVadDecision.CONTINUE
            }
        }

        if (amplitude >= speechContinueThreshold) {
            lastSpeechAtMs = elapsedMs
            return CodecVadDecision.CONTINUE
        }

        val silenceDurationMs = elapsedMs - lastSpeechAtMs
        return if (elapsedMs >= minTotalDurationMs && silenceDurationMs >= trailingSilenceMs) {
            CodecVadDecision.AUTO_SEND
        } else {
            CodecVadDecision.CONTINUE
        }
    }
}

object CodecPcmUtils {
    fun computeRmsAmplitude(pcm16Le: ByteArray, lengthBytes: Int = pcm16Le.size): Float {
        val sampleCount = (lengthBytes / 2).coerceAtMost(pcm16Le.size / 2)
        if (sampleCount <= 0) return 0f
        var sumSq = 0.0
        for (i in 0 until sampleCount) {
            val lo = pcm16Le[i * 2].toInt() and 0xFF
            val hi = pcm16Le[i * 2 + 1].toInt()
            val sample = (hi shl 8) or lo
            val norm = sample / 32768.0
            sumSq += norm * norm
        }
        val rms = sqrt(sumSq / sampleCount)
        return (rms * 4.5).toFloat().coerceIn(0f, 1f)
    }

    fun writeWavFromPcm(
        pcmFile: File,
        wavFile: File,
        sampleRate: Int = 16_000,
        channels: Int = 1,
        bitsPerSample: Int = 16,
    ): Boolean {
        if (!pcmFile.isFile || pcmFile.length() <= 0L) return false
        val dataSize = pcmFile.length().toInt()
        val byteRate = sampleRate * channels * (bitsPerSample / 8)
        val blockAlign = channels * (bitsPerSample / 8)
        val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN).apply {
            put("RIFF".toByteArray(Charsets.US_ASCII))
            putInt(36 + dataSize)
            put("WAVE".toByteArray(Charsets.US_ASCII))
            put("fmt ".toByteArray(Charsets.US_ASCII))
            putInt(16)
            putShort(1.toShort())
            putShort(channels.toShort())
            putInt(sampleRate)
            putInt(byteRate)
            putShort(blockAlign.toShort())
            putShort(bitsPerSample.toShort())
            put("data".toByteArray(Charsets.US_ASCII))
            putInt(dataSize)
        }.array()

        return try {
            BufferedOutputStream(FileOutputStream(wavFile), 16 * 1024).use { out ->
                out.write(header)
                FileInputStream(pcmFile).use { input ->
                    val buf = ByteArray(8192)
                    while (true) {
                        val read = input.read(buf)
                        if (read <= 0) break
                        out.write(buf, 0, read)
                    }
                }
                out.flush()
            }
            wavFile.isFile && wavFile.length() > 44L
        } catch (t: Throwable) {
            wavFile.delete()
            false
        }
    }
}

class CodecAudioRecorder(private val context: Context) {
    private val recording = AtomicBoolean(false)
    private var captureThread: Thread? = null
    @Volatile
    private var audioRecord: AudioRecord? = null
    @Volatile
    private var result: RecordedUtterance? = null

    val isRecording: Boolean
        get() = recording.get()

    @SuppressLint("MissingPermission")
    fun start(
        turnId: String,
        vadAutoStop: Boolean = false,
        onAmplitude: (Float) -> Unit,
        onSpeechDetected: () -> Unit = {},
        onAutoStopped: (RecordedUtterance?, Boolean) -> Unit,
    ): Boolean {
        if (recording.get()) return false
        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) return false

        val recorder = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf, READ_BYTES * 4),
            )
        } catch (t: Throwable) {
            Log.e(TAG, "AudioRecord init failed: ${t.message}")
            return false
        }
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            return false
        }
        try {
            recorder.startRecording()
        } catch (t: Throwable) {
            Log.e(TAG, "AudioRecord startRecording failed: ${t.message}")
            recorder.release()
            return false
        }

        audioRecord = recorder
        result = null
        recording.set(true)

        val dir = File(context.cacheDir, "codec_turns").apply { mkdirs() }
        captureThread = Thread(
            {
                var autoStopped = false
                var timedOutNoSpeech = false
                val utterance = captureLoop(
                    recorder = recorder,
                    dir = dir,
                    turnId = turnId,
                    vadAutoStop = vadAutoStop,
                    onAmplitude = onAmplitude,
                    onSpeechDetected = onSpeechDetected,
                    onAutoStop = { noSpeech ->
                        autoStopped = true
                        timedOutNoSpeech = noSpeech
                    },
                )
                result = utterance
                if (autoStopped) {
                    onAutoStopped(utterance, timedOutNoSpeech)
                }
            },
            "remind-codec-ptt",
        ).apply { start() }
        return true
    }

    fun stop(): RecordedUtterance? {
        if (!recording.getAndSet(false)) {
            return result
        }
        try {
            audioRecord?.stop()
        } catch (_: Throwable) {
        }
        try {
            captureThread?.join(2_500L)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        captureThread = null
        return result
    }

    fun cancel() {
        val utterance = stop()
        utterance?.file?.delete()
        result = null
    }

    private fun captureLoop(
        recorder: AudioRecord,
        dir: File,
        turnId: String,
        vadAutoStop: Boolean,
        onAmplitude: (Float) -> Unit,
        onSpeechDetected: () -> Unit,
        onAutoStop: (Boolean) -> Unit,
    ): RecordedUtterance? {
        val rawPcmFile = File(dir, "$turnId.pcm")
        val startedAtMs = System.currentTimeMillis()
        val vad = if (vadAutoStop) CodecVadEndpointDetector() else null
        var notifiedSpeech = false
        var noSpeechTimedOut = false
        var totalBytes = 0L
        try {
            BufferedOutputStream(FileOutputStream(rawPcmFile), 16 * 1024).use { pcmOut ->
                val buf = ByteArray(READ_BYTES)
                while (recording.get()) {
                    val read = recorder.read(buf, 0, buf.size)
                    if (read <= 0) {
                        if (!recording.get()) break
                        continue
                    }
                    pcmOut.write(buf, 0, read)
                    totalBytes += read
                    val amp = CodecPcmUtils.computeRmsAmplitude(buf, read)
                    onAmplitude(amp)
                    val elapsedMs = System.currentTimeMillis() - startedAtMs
                    if (vad != null) {
                        val decision = vad.onFrame(amp, elapsedMs)
                        if (vad.hasDetectedSpeech && !notifiedSpeech) {
                            notifiedSpeech = true
                            onSpeechDetected()
                        }
                        if (decision == CodecVadDecision.AUTO_SEND) {
                            recording.set(false)
                            onAutoStop(false)
                            break
                        }
                        if (decision == CodecVadDecision.NO_SPEECH_TIMEOUT) {
                            noSpeechTimedOut = true
                            recording.set(false)
                            onAutoStop(true)
                            break
                        }
                    }
                    if (elapsedMs >= MAX_DURATION_MS) {
                        recording.set(false)
                        onAutoStop(false)
                        break
                    }
                }
                pcmOut.flush()
            }
        } catch (t: Throwable) {
            Log.e(TAG, "PTT capture error: ${t.message}", t)
            rawPcmFile.delete()
            return null
        } finally {
            try {
                recorder.stop()
            } catch (_: Throwable) {
            }
            try {
                recorder.release()
            } catch (_: Throwable) {
            }
            if (audioRecord === recorder) {
                audioRecord = null
            }
            recording.set(false)
        }

        if (noSpeechTimedOut) {
            rawPcmFile.delete()
            return null
        }

        val durationMs = (totalBytes * 1000L) / (SAMPLE_RATE * 2L)
        if (durationMs < MIN_DURATION_MS || !rawPcmFile.isFile || rawPcmFile.length() == 0L) {
            rawPcmFile.delete()
            return null
        }

        val oggFile = File(dir, "$turnId.ogg")
        if (encodePcmToOggOpus(rawPcmFile, oggFile)) {
            rawPcmFile.delete()
            return RecordedUtterance(file = oggFile, ext = "ogg", durationMs = durationMs)
        }
        oggFile.delete()

        val wavFile = File(dir, "$turnId.wav")
        val wavOk = CodecPcmUtils.writeWavFromPcm(rawPcmFile, wavFile, SAMPLE_RATE, CHANNELS)
        rawPcmFile.delete()
        return if (wavOk) {
            RecordedUtterance(file = wavFile, ext = "wav", durationMs = durationMs)
        } else {
            null
        }
    }

    private fun encodePcmToOggOpus(pcmFile: File, oggFile: File): Boolean {
        var codec: MediaCodec? = null
        var muxer: MediaMuxer? = null
        var muxerStarted = false
        var trackIndex = -1
        var packetsWritten = 0
        try {
            val format = MediaFormat.createAudioFormat(
                MediaFormat.MIMETYPE_AUDIO_OPUS,
                SAMPLE_RATE,
                CHANNELS,
            ).apply {
                setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
                setInteger(MediaFormat.KEY_COMPLEXITY, 5)
                setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16 * 1024)
            }
            codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS).apply {
                configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                start()
            }
            muxer = MediaMuxer(oggFile.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_OGG)
            val info = MediaCodec.BufferInfo()
            var ptsUs = 0L

            fun drain(endOfStream: Boolean) {
                val timeoutUs = if (endOfStream) 20_000L else 0L
                var emptyLoops = 0
                while (true) {
                    val outIdx = codec!!.dequeueOutputBuffer(info, timeoutUs)
                    when {
                        outIdx == MediaCodec.INFO_TRY_AGAIN_LATER -> {
                            if (!endOfStream || ++emptyLoops >= 12) return
                        }
                        outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                            if (!muxerStarted) {
                                trackIndex = muxer!!.addTrack(codec!!.outputFormat)
                                muxer!!.start()
                                muxerStarted = true
                            }
                        }
                        outIdx >= 0 -> {
                            try {
                                val isConfig = (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0
                                if (!isConfig && info.size > 0 && muxerStarted && trackIndex >= 0) {
                                    val outBuf = codec!!.getOutputBuffer(outIdx)
                                    if (outBuf != null) {
                                        outBuf.position(info.offset)
                                        outBuf.limit(info.offset + info.size)
                                        muxer!!.writeSampleData(trackIndex, outBuf, info)
                                        packetsWritten++
                                    }
                                }
                            } finally {
                                codec!!.releaseOutputBuffer(outIdx, false)
                            }
                            if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) return
                        }
                    }
                }
            }

            FileInputStream(pcmFile).use { input ->
                val chunk = ByteArray(READ_BYTES)
                while (true) {
                    val read = input.read(chunk)
                    if (read <= 0) break
                    var offset = 0
                    while (offset < read) {
                        val inIdx = codec.dequeueInputBuffer(10_000L)
                        if (inIdx >= 0) {
                            val inBuf = codec.getInputBuffer(inIdx) ?: break
                            inBuf.clear()
                            val toCopy = minOf(inBuf.remaining(), read - offset)
                            inBuf.put(chunk, offset, toCopy)
                            codec.queueInputBuffer(inIdx, 0, toCopy, ptsUs, 0)
                            ptsUs += ((toCopy / 2) * 1_000_000L) / SAMPLE_RATE
                            offset += toCopy
                        }
                        drain(endOfStream = false)
                    }
                }
            }

            val eosIdx = codec.dequeueInputBuffer(50_000L)
            if (eosIdx >= 0) {
                codec.queueInputBuffer(eosIdx, 0, 0, ptsUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
            }
            drain(endOfStream = true)
            return muxerStarted && packetsWritten > 0 && oggFile.isFile && oggFile.length() > 64L
        } catch (t: Throwable) {
            Log.w(TAG, "Ogg/Opus encode failed, falling back to WAV: ${t.message}")
            return false
        } finally {
            try {
                if (muxerStarted) muxer?.stop()
            } catch (_: Throwable) {
            }
            try {
                muxer?.release()
            } catch (_: Throwable) {
            }
            try {
                codec?.stop()
            } catch (_: Throwable) {
            }
            try {
                codec?.release()
            } catch (_: Throwable) {
            }
        }
    }

    companion object {
        private const val TAG = "RemindCodecRecorder"
        const val SAMPLE_RATE = 16_000
        const val CHANNELS = 1
        private const val BITRATE = 24_000
        private const val READ_BYTES = 1_280 // 40 ms @ 16 kHz PCM16 mono
        const val MIN_DURATION_MS = 280L
        const val MAX_DURATION_MS = 30_000L
    }
}
