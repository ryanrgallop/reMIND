package dev.remind.wear.sync

import android.content.Context
import android.util.Log
import dev.remind.wear.WearStore
import java.io.File

object WearChunkQueue {
    private const val TAG = "RemindWearQueue"
    const val DEFAULT_MAX_BYTES: Long = 512L * 1024L * 1024L
    private const val DIR_NAME = "pending_chunks"
    private val BIN_PATTERN = Regex("""^audio_wear_[a-z0-9_]+_\d+\.bin$""")
    private val PART_PATTERN = Regex("""^(audio_wear_[a-z0-9_]+_\d+)\.part$""")

    fun pendingDir(context: Context): File = File(context.filesDir, DIR_NAME).apply { mkdirs() }

    fun waiting(dir: File): List<File> =
        dir.listFiles().orEmpty()
            .filter { it.isFile && BIN_PATTERN.matches(it.name) && it.length() > 0L }
            .sortedBy { it.name }

    fun recoverOrphanedParts(dir: File): Int {
        var recovered = 0
        for (file in dir.listFiles().orEmpty()) {
            val match = PART_PATTERN.matchEntire(file.name) ?: continue
            if (!file.isFile) continue
            if (file.length() <= 0L) {
                file.delete()
                continue
            }
            val target = File(dir, "${match.groupValues[1]}.bin")
            if (target.exists()) {
                file.delete()
                continue
            }
            if (file.renameTo(target)) {
                recovered++
            }
        }
        return recovered
    }

    fun recoverOrphanedParts(context: Context): Int {
        if (WearStore.state.value.isRecording) return 0
        val count = recoverOrphanedParts(pendingDir(context))
        if (count > 0) {
            Log.i(TAG, "Recovered $count orphaned .part chunk(s) into upload queue")
            refreshState(context)
        }
        return count
    }

    fun deleteByName(dir: File, filename: String): Boolean {
        if (!BIN_PATTERN.matches(filename)) return false
        val target = File(dir, filename)
        return target.exists() && target.delete()
    }

    fun trim(dir: File, maxBytes: Long = DEFAULT_MAX_BYTES): Int {
        val files = waiting(dir).toMutableList()
        var total = files.sumOf { it.length() }
        var dropped = 0
        while (total > maxBytes && files.isNotEmpty()) {
            val oldest = files.removeAt(0)
            total -= oldest.length()
            if (oldest.delete()) dropped++
        }
        return dropped
    }

    fun trim(context: Context, maxBytes: Long = DEFAULT_MAX_BYTES): Int {
        val dropped = trim(pendingDir(context), maxBytes)
        refreshState(context)
        return dropped
    }

    fun refreshState(context: Context) {
        val files = waiting(pendingDir(context))
        val totalBytes = files.sumOf { it.length() }
        WearStore.update {
            it.copy(
                queuedChunks = files.size,
                queuedBytes = totalBytes,
            )
        }
    }
}
