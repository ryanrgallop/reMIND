package dev.remind.wear.audio

import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Log
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Writes 16 kHz mono PCM16 audio into `omi-backend`'s `/v2/sync-local-files` `.bin` format:
 * repeated `[4-byte little-endian uint32 frame_length][frame_bytes]`.
 *
 * Uses Android's built-in `audio/opus` MediaCodec encoder (24 kbps, 20 ms / 320-sample frames)
 * into `audio_wear_opus_fs320_<epoch_sec>.bin` (~180 KB/min). If `audio/opus` is unavailable
 * on a given watch, falls back cleanly to `audio_wear_pcm16_16000_1_<epoch_sec>.bin`.
 *
 * Writes to `<name>.part` and atomically renames to `<name>.bin` on [finish], so uploaders
 * never read a half-written piece.
 */
class OpusBinWriter(
    private val dir: File,
    startedAtMs: Long,
) {
    private val epochSec = (startedAtMs / 1000L).coerceAtLeast(1L)
    private var codec: MediaCodec? = null
    private val useOpus: Boolean
    private val finalFile: File
    private val partFile: File
    private val out: BufferedOutputStream
    private var ptsUs = 0L
    private var framesWritten = 0
    private var closed = false
    private val lenScratch = ByteArray(4)

    init {
        dir.mkdirs()
        codec = tryStartOpusEncoder()
        useOpus = codec != null
        val baseName = if (useOpus) {
            "audio_wear_opus_fs320_$epochSec"
        } else {
            "audio_wear_pcm16_16000_1_$epochSec"
        }
        finalFile = File(dir, "$baseName.bin")
        partFile = File(dir, "$baseName.part")
        out = BufferedOutputStream(FileOutputStream(partFile), 16 * 1024)
    }

    fun writePcm(pcm16Le: ByteArray, lengthBytes: Int = pcm16Le.size) {
        if (closed || lengthBytes <= 0) return
        val activeCodec = codec
        if (activeCodec == null) {
            writeLengthPrefixedFrame(pcm16Le, 0, lengthBytes)
            return
        }
        var offset = 0
        while (offset < lengthBytes) {
            val idx = activeCodec.dequeueInputBuffer(CODEC_TIMEOUT_US)
            if (idx >= 0) {
                val buf = activeCodec.getInputBuffer(idx) ?: break
                buf.clear()
                val toCopy = minOf(buf.remaining(), lengthBytes - offset)
                buf.put(pcm16Le, offset, toCopy)
                activeCodec.queueInputBuffer(idx, 0, toCopy, ptsUs, 0)
                val samples = toCopy / 2
                ptsUs += (samples * 1_000_000L) / SAMPLE_RATE
                offset += toCopy
            }
            drainCodec(activeCodec, endOfStream = false)
        }
    }

    fun finish(): File? {
        if (closed) return null
        closed = true
        val activeCodec = codec
        if (activeCodec != null) {
            try {
                val idx = activeCodec.dequeueInputBuffer(50_000L)
                if (idx >= 0) {
                    activeCodec.queueInputBuffer(idx, 0, 0, ptsUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                }
                drainCodec(activeCodec, endOfStream = true)
            } catch (t: Throwable) {
                Log.w(TAG, "Opus EOS drain error: ${t.message}")
            } finally {
                try {
                    activeCodec.stop()
                } catch (_: Throwable) {
                }
                try {
                    activeCodec.release()
                } catch (_: Throwable) {
                }
                codec = null
            }
        }
        try {
            out.flush()
            out.close()
        } catch (_: Throwable) {
        }

        if (framesWritten <= 0 || !partFile.exists() || partFile.length() == 0L) {
            partFile.delete()
            return null
        }
        if (finalFile.exists()) {
            finalFile.delete()
        }
        return if (partFile.renameTo(finalFile)) {
            finalFile
        } else {
            Log.w(TAG, "Failed to rename ${partFile.name} -> ${finalFile.name}")
            partFile.delete()
            null
        }
    }

    fun abort() {
        if (closed) return
        closed = true
        codec?.let {
            try {
                it.stop()
            } catch (_: Throwable) {
            }
            try {
                it.release()
            } catch (_: Throwable) {
            }
        }
        codec = null
        try {
            out.close()
        } catch (_: Throwable) {
        }
        partFile.delete()
    }

    private fun drainCodec(activeCodec: MediaCodec, endOfStream: Boolean) {
        val info = MediaCodec.BufferInfo()
        val timeoutUs = if (endOfStream) 20_000L else 0L
        var eosLoops = 0
        while (true) {
            val outIdx = activeCodec.dequeueOutputBuffer(info, timeoutUs)
            if (outIdx == MediaCodec.INFO_TRY_AGAIN_LATER) {
                if (!endOfStream || ++eosLoops >= 10) break
                continue
            }
            if (outIdx < 0) continue
            try {
                val isConfig = (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0
                if (!isConfig && info.size > 0) {
                    val outBuf = activeCodec.getOutputBuffer(outIdx)
                    if (outBuf != null) {
                        outBuf.position(info.offset)
                        outBuf.limit(info.offset + info.size)
                        val packet = ByteArray(info.size)
                        outBuf.get(packet)
                        writeLengthPrefixedFrame(packet, 0, packet.size)
                    }
                }
            } finally {
                activeCodec.releaseOutputBuffer(outIdx, false)
            }
            if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) break
        }
    }

    private fun writeLengthPrefixedFrame(bytes: ByteArray, offset: Int, length: Int) {
        if (length <= 0) return
        ByteBuffer.wrap(lenScratch).order(ByteOrder.LITTLE_ENDIAN).putInt(length)
        out.write(lenScratch)
        out.write(bytes, offset, length)
        framesWritten++
    }

    companion object {
        private const val TAG = "RemindOpusWriter"
        private const val SAMPLE_RATE = 16_000
        private const val CHANNELS = 1
        private const val BITRATE = 24_000
        private const val CODEC_TIMEOUT_US = 10_000L

        private fun tryStartOpusEncoder(): MediaCodec? {
            return try {
                val format = MediaFormat.createAudioFormat(
                    MediaFormat.MIMETYPE_AUDIO_OPUS,
                    SAMPLE_RATE,
                    CHANNELS,
                ).apply {
                    setInteger(MediaFormat.KEY_BIT_RATE, BITRATE)
                    setInteger(MediaFormat.KEY_COMPLEXITY, 5)
                    setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16 * 1024)
                }
                MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_OPUS).apply {
                    configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                    start()
                }
            } catch (t: Throwable) {
                Log.w(TAG, "MediaCodec Opus unavailable, using PCM16 fallback: ${t.message}")
                null
            }
        }
    }
}
