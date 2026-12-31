package dev.remind.wear.audio

/**
 * VAD-gated piece state machine inspired by Bitty (MIT, avilabss/bitty.cool).
 *
 * When [vadEnabled] is true, quiet audio is kept only in a rolling [leadMs] lead-in
 * ring buffer so nothing is encoded or written to flash during silence. Once speech
 * begins, a piece opens with the lead-in chunks (preventing clipped first words) and
 * closes after [quietMs] of silence or rolls at [longestMs].
 *
 * When [vadEnabled] is false, audio is written continuously and rolled at [longestMs].
 */
class PiecesStateMachine(
    private val chunkMs: Long = CHUNK_MS,
    private val leadMs: Long = LEAD_MS,
    private val quietMs: Long = QUIET_MS,
    private val longestMs: Long = LONGEST_MS,
    private val minStartChunks: Int = MIN_START_CHUNKS,
) {
    sealed interface Action {
        data class Begin(val startedAtMs: Long, val leadChunks: List<ByteArray>) : Action
        data object Append : Action
        data object End : Action
        data class Roll(val nextStartedAtMs: Long) : Action
    }

    private val requiredStartChunks = minStartChunks.coerceAtLeast(1)
    private val leadChunksCap = ((leadMs / chunkMs).toInt().coerceAtLeast(1)) + (requiredStartChunks - 1)
    private val lead = ArrayDeque<ByteArray>(leadChunksCap + 1)
    private var beganAtMs: Long? = null
    private var lastVoiceMs: Long = 0L
    private var voicedStartStreak: Int = 0

    val isPieceOpen: Boolean
        get() = beganAtMs != null

    fun reset() {
        lead.clear()
        beganAtMs = null
        lastVoiceMs = 0L
        voicedStartStreak = 0
    }

    fun onChunk(chunk: ByteArray, voiced: Boolean, nowMs: Long, vadEnabled: Boolean): Action? {
        val effectiveVoiced = if (vadEnabled) voiced else true
        val start = beganAtMs
        if (start == null) {
            if (!effectiveVoiced) {
                voicedStartStreak = 0
                lead.addLast(chunk)
                while (lead.size > leadChunksCap) {
                    lead.removeFirst()
                }
                return null
            }
            if (vadEnabled) {
                voicedStartStreak++
                if (voicedStartStreak < requiredStartChunks) {
                    lead.addLast(chunk)
                    while (lead.size > leadChunksCap) {
                        lead.removeFirst()
                    }
                    return null
                }
            }
            voicedStartStreak = 0
            lastVoiceMs = nowMs
            val leadSnapshot = lead.toList()
            lead.clear()
            val at = nowMs - (leadSnapshot.size + 1) * chunkMs
            beganAtMs = at
            return Action.Begin(at, leadSnapshot)
        }

        if (effectiveVoiced) {
            lastVoiceMs = nowMs
        }
        if (vadEnabled && nowMs - lastVoiceMs >= quietMs) {
            beganAtMs = null
            voicedStartStreak = 0
            lead.clear()
            lead.addLast(chunk)
            return Action.End
        }

        val chunkStartAt = nowMs - chunkMs
        if (chunkStartAt - start >= longestMs) {
            beganAtMs = chunkStartAt
            return Action.Roll(chunkStartAt)
        }

        return Action.Append
    }

    companion object {
        const val CHUNK_MS = 200L
        const val LEAD_MS = 1_000L
        const val QUIET_MS = 30_000L
        const val LONGEST_MS = 5 * 60 * 1_000L
        const val MIN_START_CHUNKS = 2
    }
}
