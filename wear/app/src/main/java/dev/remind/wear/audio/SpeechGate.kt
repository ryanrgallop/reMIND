package dev.remind.wear.audio

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.res.AssetManager
import android.util.Log
import java.io.Closeable
import java.nio.FloatBuffer
import java.nio.LongBuffer
import kotlin.math.sqrt

/**
 * On-watch speech detector using Silero VAD v5 (`assets/vad/silero_vad.onnx`, 16 kHz mono,
 * 512-sample / 32 ms windows with 64-sample context and persistent [2, 1, 128] RNN state).
 *
 * Falls back to a lightweight RMS energy threshold if ONNX Runtime cannot initialize.
 * Not thread-safe: invoke from the single recorder thread.
 */
class SpeechGate(assets: AssetManager) : Closeable {
    private var env: OrtEnvironment? = null
    private var session: OrtSession? = null
    private val contextBuf = FloatArray(CONTEXT_SAMPLES)
    private val windowBuf = FloatArray(WINDOW_SAMPLES)
    private var filled = 0
    private var rnnState = FloatArray(STATE_SIZE)

    val usingSilero: Boolean
        get() = session != null

    init {
        try {
            val ortEnv = OrtEnvironment.getEnvironment()
            val modelBytes = assets.open(MODEL_ASSET).use { it.readBytes() }
            val opts = OrtSession.SessionOptions().apply {
                setIntraOpNumThreads(1)
                setInterOpNumThreads(1)
            }
            val ortSession = ortEnv.createSession(modelBytes, opts)
            env = ortEnv
            session = ortSession
            Log.i(TAG, "Silero VAD v5 initialized")
        } catch (t: Throwable) {
            Log.w(TAG, "Silero VAD unavailable, using RMS energy gate: ${t.message}")
            close()
        }
    }

    fun reset() {
        contextBuf.fill(0f)
        rnnState.fill(0f)
        filled = 0
    }

    fun speechProbability(pcm16Le: ByteArray, lengthBytes: Int = pcm16Le.size): Float? {
        val ortSession = session
        val ortEnv = env
        if (ortSession == null || ortEnv == null) {
            return null
        }

        var maxProb = 0f
        val sampleCount = lengthBytes / 2
        for (i in 0 until sampleCount) {
            val lo = pcm16Le[2 * i].toInt() and 0xFF
            val hi = pcm16Le[2 * i + 1].toInt()
            val sample = ((hi shl 8) or lo).toShort() / 32768f
            windowBuf[filled++] = sample
            if (filled == WINDOW_SAMPLES) {
                val prob = scoreWindow(ortEnv, ortSession)
                if (prob > maxProb) {
                    maxProb = prob
                }
                System.arraycopy(windowBuf, WINDOW_SAMPLES - CONTEXT_SAMPLES, contextBuf, 0, CONTEXT_SAMPLES)
                filled = 0
            }
        }
        return maxProb
    }

    fun voicedWindowCount(
        pcm16Le: ByteArray,
        lengthBytes: Int = pcm16Le.size,
        threshold: Float = SPEECH_THRESHOLD,
    ): Int? {
        val ortSession = session
        val ortEnv = env
        if (ortSession == null || ortEnv == null) {
            return null
        }

        var voicedWindows = 0
        val sampleCount = lengthBytes / 2
        for (i in 0 until sampleCount) {
            val lo = pcm16Le[2 * i].toInt() and 0xFF
            val hi = pcm16Le[2 * i + 1].toInt()
            val sample = ((hi shl 8) or lo).toShort() / 32768f
            windowBuf[filled++] = sample
            if (filled == WINDOW_SAMPLES) {
                val prob = scoreWindow(ortEnv, ortSession)
                if (prob >= threshold) {
                    voicedWindows++
                }
                System.arraycopy(windowBuf, WINDOW_SAMPLES - CONTEXT_SAMPLES, contextBuf, 0, CONTEXT_SAMPLES)
                filled = 0
            }
        }
        return voicedWindows
    }

    fun hasVoice(pcm16Le: ByteArray, lengthBytes: Int = pcm16Le.size): Boolean {
        val voicedWindows = voicedWindowCount(pcm16Le, lengthBytes)
            ?: return hasVoiceRms(pcm16Le, lengthBytes)
        return voicedWindows >= MIN_VOICED_WINDOWS
    }

    private fun scoreWindow(ortEnv: OrtEnvironment, ortSession: OrtSession): Float {
        val input = FloatArray(CONTEXT_SAMPLES + WINDOW_SAMPLES)
        System.arraycopy(contextBuf, 0, input, 0, CONTEXT_SAMPLES)
        System.arraycopy(windowBuf, 0, input, CONTEXT_SAMPLES, WINDOW_SAMPLES)

        val inputTensor = OnnxTensor.createTensor(
            ortEnv,
            FloatBuffer.wrap(input),
            longArrayOf(1L, input.size.toLong()),
        )
        val stateTensor = OnnxTensor.createTensor(
            ortEnv,
            FloatBuffer.wrap(rnnState),
            longArrayOf(2L, 1L, 128L),
        )
        val srTensor = OnnxTensor.createTensor(
            ortEnv,
            LongBuffer.wrap(longArrayOf(SAMPLE_RATE.toLong())),
            longArrayOf(),
        )
        return try {
            ortSession.run(
                mapOf(
                    "input" to inputTensor,
                    "state" to stateTensor,
                    "sr" to srTensor,
                ),
            ).use { result ->
                val probOut = result.get("output").orElse(null)?.value as? Array<*>
                val probRow = probOut?.firstOrNull() as? FloatArray
                val prob = probRow?.firstOrNull() ?: 0f

                val nextState = result.get("stateN").orElse(null) as? OnnxTensor
                nextState?.floatBuffer?.let { buf ->
                    if (buf.remaining() == STATE_SIZE) {
                        buf.get(rnnState)
                    }
                }
                prob
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Silero VAD inference error: ${t.message}")
            0f
        } finally {
            inputTensor.close()
            stateTensor.close()
            srTensor.close()
        }
    }

    private fun hasVoiceRms(pcm16Le: ByteArray, lengthBytes: Int): Boolean {
        val sampleCount = lengthBytes / 2
        if (sampleCount <= 0) return false
        var sumSq = 0.0
        for (i in 0 until sampleCount) {
            val lo = pcm16Le[2 * i].toInt() and 0xFF
            val hi = pcm16Le[2 * i + 1].toInt()
            val s = ((hi shl 8) or lo).toShort() / 32768.0
            sumSq += s * s
        }
        val rms = sqrt(sumSq / sampleCount)
        return rms >= RMS_FALLBACK_THRESHOLD
    }

    override fun close() {
        try {
            session?.close()
        } catch (_: Throwable) {
        }
        session = null
        env = null
    }

    companion object {
        private const val TAG = "RemindSpeechGate"
        private const val MODEL_ASSET = "vad/silero_vad.onnx"
        private const val SAMPLE_RATE = 16_000
        private const val CONTEXT_SAMPLES = 64
        private const val WINDOW_SAMPLES = 512
        private const val STATE_SIZE = 2 * 1 * 128
        private const val SPEECH_THRESHOLD = 0.6f
        private const val MIN_VOICED_WINDOWS = 2
        private const val RMS_FALLBACK_THRESHOLD = 0.018
    }
}
