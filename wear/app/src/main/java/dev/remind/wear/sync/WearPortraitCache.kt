package dev.remind.wear.sync

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.Log
import java.io.File
import java.util.LinkedHashMap

object WearPortraitCache {
    private const val TAG = "RemindPortraitCache"
    private const val DIR_NAME = "codec_avatars"
    private const val MAX_PORTRAIT_BYTES = 512 * 1024
    private const val MAX_MEMORY_ENTRIES = 12

    private val memoryLock = Any()
    private val memoryCache = object : LinkedHashMap<String, Bitmap>(MAX_MEMORY_ENTRIES, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Bitmap>?): Boolean =
            size > MAX_MEMORY_ENTRIES
    }

    fun cacheDir(context: Context): File = File(context.filesDir, DIR_NAME).apply { mkdirs() }

    fun avatarFile(dir: File, agentId: String): File? {
        if (!CodecRosterParser.isValidId(agentId)) return null
        return File(dir, "$agentId.png")
    }

    fun hashFile(dir: File, agentId: String): File? {
        if (!CodecRosterParser.isValidId(agentId)) return null
        return File(dir, "$agentId.sha256")
    }

    fun readHash(dir: File, agentId: String): String {
        val file = hashFile(dir, agentId) ?: return ""
        return if (file.isFile) {
            try {
                file.readText(Charsets.UTF_8).trim()
            } catch (_: Throwable) {
                ""
            }
        } else {
            ""
        }
    }

    fun save(dir: File, agentId: String, pngBytes: ByteArray, avatarHash: String = ""): Boolean {
        if (!CodecRosterParser.isValidId(agentId)) return false
        if (pngBytes.isEmpty() || pngBytes.size > MAX_PORTRAIT_BYTES) return false
        dir.mkdirs()
        val target = avatarFile(dir, agentId) ?: return false
        val hashTarget = hashFile(dir, agentId) ?: return false
        if (avatarHash.isNotEmpty() && target.isFile && target.length() > 0L && readHash(dir, agentId) == avatarHash) {
            return true
        }
        val tmp = File(dir, "$agentId.${System.nanoTime()}.tmp")
        return try {
            tmp.writeBytes(pngBytes)
            if (target.exists()) target.delete()
            val moved = tmp.renameTo(target)
            if (!moved) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
            if (avatarHash.isNotEmpty()) {
                hashTarget.writeText(avatarHash, Charsets.UTF_8)
            } else if (hashTarget.exists()) {
                hashTarget.delete()
            }
            synchronized(memoryLock) {
                memoryCache.remove(agentId)
            }
            target.isFile && target.length() > 0L
        } catch (t: Throwable) {
            tmp.delete()
            Log.w(TAG, "Failed saving portrait for $agentId: ${t.message}")
            false
        }
    }

    fun save(context: Context, agentId: String, pngBytes: ByteArray, avatarHash: String = ""): Boolean =
        save(cacheDir(context), agentId, pngBytes, avatarHash)

    fun readBytes(dir: File, agentId: String): ByteArray? {
        val target = avatarFile(dir, agentId) ?: return null
        if (!target.isFile || target.length() <= 0L) return null
        return try {
            target.readBytes()
        } catch (_: Throwable) {
            null
        }
    }

    fun loadBitmap(context: Context, agentId: String): Bitmap? {
        if (!CodecRosterParser.isValidId(agentId)) return null
        synchronized(memoryLock) {
            memoryCache[agentId]?.takeUnless { it.isRecycled }?.let { return it }
        }
        val file = avatarFile(cacheDir(context), agentId) ?: return null
        if (!file.isFile || file.length() <= 0L) return null
        val decoded = try {
            BitmapFactory.decodeFile(file.absolutePath)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed decoding portrait for $agentId: ${t.message}")
            null
        } ?: return null
        synchronized(memoryLock) {
            memoryCache[agentId] = decoded
        }
        return decoded
    }

    fun prune(dir: File, validAgentIds: Set<String>): Int {
        if (!dir.isDirectory) return 0
        var removed = 0
        for (file in dir.listFiles().orEmpty()) {
            if (!file.isFile) continue
            val stem = file.name.substringBefore('.')
            if (stem !in validAgentIds) {
                if (file.delete()) {
                    removed++
                }
                synchronized(memoryLock) {
                    memoryCache.remove(stem)
                }
            }
        }
        return removed
    }

    fun prune(context: Context, validAgentIds: Set<String>): Int = prune(cacheDir(context), validAgentIds)

    fun clearMemory() {
        synchronized(memoryLock) {
            memoryCache.clear()
        }
    }
}
