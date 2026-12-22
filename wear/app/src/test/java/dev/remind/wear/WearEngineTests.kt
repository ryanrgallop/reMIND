package dev.remind.wear

import dev.remind.wear.audio.PiecesStateMachine
import dev.remind.wear.sync.WearChunkQueue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class WearEngineTests {
    @Test
    fun vadModeKeepsSilenceOutOfFlashAndPreservesLeadIn() {
        val sm = PiecesStateMachine(
            chunkMs = 200L,
            leadMs = 600L,
            quietMs = 1_000L,
            longestMs = 2_000L,
        )
        val c1 = byteArrayOf(1)
        val c2 = byteArrayOf(2)
        val c3 = byteArrayOf(3)
        val c4 = byteArrayOf(4)

        assertNull(sm.onChunk(c1, voiced = false, nowMs = 200L, vadEnabled = true))
        assertNull(sm.onChunk(c2, voiced = false, nowMs = 400L, vadEnabled = true))
        assertNull(sm.onChunk(c3, voiced = false, nowMs = 600L, vadEnabled = true))

        val begin = sm.onChunk(c4, voiced = true, nowMs = 800L, vadEnabled = true)
        assertTrue(begin is PiecesStateMachine.Action.Begin)
        begin as PiecesStateMachine.Action.Begin
        assertEquals(3, begin.leadChunks.size)
        assertEquals(0L, begin.startedAtMs)

        // Silence until quietMs triggers End
        assertEquals(PiecesStateMachine.Action.Append, sm.onChunk(c1, voiced = false, nowMs = 1_000L, vadEnabled = true))
        assertEquals(PiecesStateMachine.Action.Append, sm.onChunk(c1, voiced = false, nowMs = 1_600L, vadEnabled = true))
        assertEquals(PiecesStateMachine.Action.End, sm.onChunk(c1, voiced = false, nowMs = 1_800L, vadEnabled = true))
    }

    @Test
    fun continuousModeRollsAtLongestWithoutDroppingSilence() {
        val sm = PiecesStateMachine(
            chunkMs = 500L,
            leadMs = 500L,
            quietMs = 1_000L,
            longestMs = 1_500L,
        )
        val c = byteArrayOf(9)
        assertTrue(sm.onChunk(c, voiced = false, nowMs = 500L, vadEnabled = false) is PiecesStateMachine.Action.Begin)
        assertEquals(PiecesStateMachine.Action.Append, sm.onChunk(c, voiced = false, nowMs = 1_000L, vadEnabled = false))
        assertEquals(PiecesStateMachine.Action.Append, sm.onChunk(c, voiced = false, nowMs = 1_500L, vadEnabled = false))
        val roll = sm.onChunk(c, voiced = false, nowMs = 2_000L, vadEnabled = false)
        assertTrue(roll is PiecesStateMachine.Action.Roll)
    }

    @Test
    fun chunkQueueOrdersOldestFirstAndTrimsBoundedCap() {
        val dir = Files.createTempDirectory("remind-wear-queue").toFile()
        try {
            val f1 = File(dir, "audio_wear_opus_fs320_1700000100.bin").apply { writeBytes(ByteArray(100)) }
            val f2 = File(dir, "audio_wear_opus_fs320_1700000200.bin").apply { writeBytes(ByteArray(100)) }
            val f3 = File(dir, "audio_wear_opus_fs320_1700000300.bin").apply { writeBytes(ByteArray(100)) }
            File(dir, "audio_wear_opus_fs320_1700000400.part").writeBytes(ByteArray(100))

            val waiting = WearChunkQueue.waiting(dir)
            assertEquals(listOf(f1.name, f2.name, f3.name), waiting.map { it.name })

            val dropped = WearChunkQueue.trim(dir, maxBytes = 200L)
            assertEquals(1, dropped)
            assertEquals(listOf(f2.name, f3.name), WearChunkQueue.waiting(dir).map { it.name })
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun orphanedPartFilesRecoverIntoPendingQueueAndEmptyPartsDelete() {
        val dir = Files.createTempDirectory("remind-wear-parts").toFile()
        try {
            File(dir, "audio_wear_opus_fs320_1700000500.part").writeBytes(ByteArray(64))
            File(dir, "audio_wear_opus_fs320_1700000600.part").writeBytes(ByteArray(0))
            val recovered = WearChunkQueue.recoverOrphanedParts(dir)
            assertEquals(1, recovered)
            assertEquals(
                listOf("audio_wear_opus_fs320_1700000500.bin"),
                WearChunkQueue.waiting(dir).map { it.name },
            )
            assertEquals(1, dir.listFiles().orEmpty().size)
        } finally {
            dir.deleteRecursively()
        }
    }
}
