package dev.remind.wear.sync

import org.json.JSONArray
import org.json.JSONObject

enum class CodecTurnState {
    IDLE,
    CONNECTING,
    LISTENING,
    THINKING,
    SPEAKING,
    ERROR,
}

enum class CodecInputMode(val wireValue: String, val badgeLabel: String) {
    HANDS_FREE_VAD("vad", "AUTO"),
    WALKIE_TALKIE("ptt", "HOLD");

    fun toggled(): CodecInputMode = when (this) {
        HANDS_FREE_VAD -> WALKIE_TALKIE
        WALKIE_TALKIE -> HANDS_FREE_VAD
    }

    companion object {
        fun fromWire(raw: String?): CodecInputMode = when (raw?.trim()?.lowercase()) {
            "ptt", "hold", "walkie_talkie" -> WALKIE_TALKIE
            else -> HANDS_FREE_VAD
        }
    }
}

/**
 * Watch-surface approval decisions are intentionally restricted to one-time allow or deny.
 * Persistent "Always" grants are never permitted from the wrist.
 */
enum class WristApprovalDecision(val wireValue: String) {
    ALLOW_ONCE("allow_once"),
    DENY("deny"),
}

data class CodecApprovalItem(
    val id: String,
    val kind: String = "mcp_mutation",
    val agentId: String = "",
    val agentName: String = "Agent",
    val title: String = "",
    val summary: String = "",
    val actionType: String = "",
    val scope: String = "",
    val argumentsSummary: String = "",
    val expiresAtMs: Long = 0L,
    val createdAtMs: Long = 0L,
    val submitting: Boolean = false,
)

data class CodecRingAlert(
    val id: String,
    val agentId: String = "",
    val agentName: String = "Agent",
    val reason: String = "completed_work",
    val title: String = "",
    val message: String = "",
    val approvalId: String? = null,
    val audioUrl: String = "",
    val audioContentType: String = "",
    val chatSessionId: String = "",
    val messageId: String = "",
    val replyText: String = "",
    val priority: String = "normal",
    val createdAtMs: Long = 0L,
) {
    val isCallbackReady: Boolean
        get() = reason == "callback_ready"
}

data class CodecApprovalResult(
    val approvalId: String,
    val ok: Boolean,
    val decision: String = "",
    val status: String = "",
    val message: String = "",
)

data class CodecAgent(
    val id: String,
    val name: String,
    val displayName: String = "",
    val adapter: String = "openai",
    val isDefault: Boolean = false,
    val threadMode: String = "main",
    val hasAvatar: Boolean = false,
    val avatarHash: String = "",
    val voiceId: String = "",
    val nativeTts: Boolean = false,
) {
    val label: String
        get() = displayName.trim().ifEmpty { name.trim() }.ifEmpty { "Agent" }
}

data class CodecTurnEvent(
    val turnId: String,
    val agentId: String,
    val event: String,
    val transcript: String = "",
    val statusText: String = "",
    val replyText: String = "",
    val hasAudio: Boolean = false,
    val streamedAudioChunks: Int = 0,
    val delegated: Boolean = false,
    val jobId: String? = null,
    val ttsSource: String? = null,
    val ttsVoiceId: String? = null,
    val ttsError: String? = null,
    val error: String? = null,
)

sealed class ChunkQueueAction {
    data class PlayNow(val file: java.io.File) : ChunkQueueAction()
    data class Drop(val file: java.io.File) : ChunkQueueAction()
    object Queued : ChunkQueueAction()
    object WaitingForMore : ChunkQueueAction()
    object AllFinished : ChunkQueueAction()
    object Ignore : ChunkQueueAction()
}

/**
 * Strict-order playback queue for sentence-streamed TTS audio chunks on the watch.
 * Plays chunk 0 immediately upon arrival while later chunks are still transferring over BT.
 */
class CodecAudioChunkQueue {
    private val lock = Any()
    private var activeTurnId: String? = null
    private var nextPlayIndex: Int = 0
    private var isPlaying: Boolean = false
    private var finalChunkIndex: Int? = null
    private var expectedTotalChunks: Int? = null
    private val buffered = java.util.TreeMap<Int, java.io.File>()

    fun reset(newTurnId: String? = null): List<java.io.File> = synchronized(lock) {
        val orphans = buffered.values.toList()
        buffered.clear()
        activeTurnId = newTurnId
        nextPlayIndex = 0
        isPlaying = false
        finalChunkIndex = null
        expectedTotalChunks = null
        orphans
    }

    fun enqueue(turnId: String, chunkIndex: Int, isFinal: Boolean, file: java.io.File): ChunkQueueAction =
        synchronized(lock) {
            if (chunkIndex < 0) return ChunkQueueAction.Drop(file)
            if (activeTurnId == null) {
                activeTurnId = turnId
            } else if (activeTurnId != turnId) {
                return ChunkQueueAction.Drop(file)
            }
            if (chunkIndex < nextPlayIndex) {
                return ChunkQueueAction.Drop(file)
            }
            if (isFinal) {
                finalChunkIndex = chunkIndex
            }
            buffered.put(chunkIndex, file)?.let { prev ->
                if (prev != file) prev.delete()
            }
            if (!isPlaying) {
                val head = buffered.remove(nextPlayIndex)
                if (head != null) {
                    nextPlayIndex++
                    isPlaying = true
                    return ChunkQueueAction.PlayNow(head)
                }
            }
            return ChunkQueueAction.Queued
        }

    fun onChunkCompleted(turnId: String): ChunkQueueAction = synchronized(lock) {
        if (activeTurnId != turnId) return ChunkQueueAction.Ignore
        isPlaying = false
        val nextFile = buffered.remove(nextPlayIndex)
        if (nextFile != null) {
            nextPlayIndex++
            isPlaying = true
            return ChunkQueueAction.PlayNow(nextFile)
        }
        val reachedFinal = (finalChunkIndex != null && nextPlayIndex > finalChunkIndex!!) ||
            (expectedTotalChunks != null && nextPlayIndex >= expectedTotalChunks!!)
        if (reachedFinal) {
            activeTurnId = null
            return ChunkQueueAction.AllFinished
        }
        return ChunkQueueAction.WaitingForMore
    }

    fun onTurnDone(turnId: String, totalChunks: Int): ChunkQueueAction = synchronized(lock) {
        if (totalChunks <= 0) return ChunkQueueAction.Ignore
        if (activeTurnId == null) {
            activeTurnId = turnId
        } else if (activeTurnId != turnId) {
            return ChunkQueueAction.Ignore
        }
        expectedTotalChunks = totalChunks
        if (!isPlaying && nextPlayIndex >= totalChunks) {
            activeTurnId = null
            return ChunkQueueAction.AllFinished
        }
        return ChunkQueueAction.WaitingForMore
    }
}

data class CodecUiState(
    val agents: List<CodecAgent> = emptyList(),
    val selectedAgentId: String? = null,
    val inputMode: CodecInputMode = CodecInputMode.HANDS_FREE_VAD,
    val turnState: CodecTurnState = CodecTurnState.IDLE,
    val activeTurnId: String? = null,
    val awaitingAudioTurnId: String? = null,
    val speechDetected: Boolean = false,
    val lastTurnDelegated: Boolean = false,
    val amplitude: Float = 0f,
    val amplitudeHistory: List<Float> = List(AMPLITUDE_HISTORY_SIZE) { 0f },
    val listeningStartedAtMs: Long = 0L,
    val transcript: String = "",
    val statusText: String = "",
    val captionText: String = "",
    val captionsByAgent: Map<String, String> = emptyMap(),
    val ttsSource: String? = null,
    val errorMessage: String? = null,
    val passivePausedForCodec: Boolean = false,
    val avatarRevision: Int = 0,
    val staticBurstNonce: Int = 0,
    val lastSyncedAtMs: Long = 0L,
    val pendingApprovals: List<CodecApprovalItem> = emptyList(),
    val focusedApprovalId: String? = null,
    val activeRing: CodecRingAlert? = null,
    val approvalStatusMessage: String? = null,
    val playbackProgress: Float = 0f,
) {
    val selectedIndex: Int
        get() = CodecRosterParser.resolveSelectedAgentIndex(agents, selectedAgentId)

    val activeAgent: CodecAgent?
        get() = agents.getOrNull(selectedIndex)

    val activeFrequency: String
        get() = CodecRosterParser.frequencyForIndex(selectedIndex)

    val activeApproval: CodecApprovalItem?
        get() {
            if (pendingApprovals.isEmpty()) return null
            val ringApprovalId = activeRing?.approvalId
            if (!ringApprovalId.isNullOrBlank()) {
                pendingApprovals.firstOrNull { it.id == ringApprovalId }?.let { return it }
            }
            if (!focusedApprovalId.isNullOrBlank()) {
                pendingApprovals.firstOrNull { it.id == focusedApprovalId }?.let { return it }
            }
            return pendingApprovals.firstOrNull()
        }

    val isTurnActive: Boolean
        get() = turnState == CodecTurnState.CONNECTING ||
            turnState == CodecTurnState.LISTENING ||
            turnState == CodecTurnState.THINKING ||
            turnState == CodecTurnState.SPEAKING

    companion object {
        const val AMPLITUDE_HISTORY_SIZE = 16
    }
}

object CodecRosterParser {
    private val VALID_ID_REGEX = Regex("""^[a-zA-Z0-9_-]{1,80}$""")
    private val FREQUENCIES = listOf(
        "140.85",
        "141.12",
        "141.80",
        "140.15",
        "140.96",
        "141.52",
        "140.48",
        "141.94",
    )

    fun isValidId(value: String): Boolean = VALID_ID_REGEX.matches(value)

    fun frequencyForIndex(index: Int): String {
        if (index < 0) return FREQUENCIES[0]
        if (index < FREQUENCIES.size) return FREQUENCIES[index]
        val hundredths = 14010 + ((index * 37) % 190)
        return "%d.%02d".format(hundredths / 100, hundredths % 100)
    }

    fun parseAgentsJson(raw: String): List<CodecAgent> {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return emptyList()
        return try {
            val arr = JSONArray(trimmed)
            val parsed = mutableListOf<CodecAgent>()
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val id = obj.optString("id", "").trim()
                if (!isValidId(id)) continue
                parsed += CodecAgent(
                    id = id,
                    name = obj.optString("name", "").trim(),
                    displayName = obj.optString("displayName", "").trim(),
                    adapter = obj.optString("adapter", "openai").trim().ifEmpty { "openai" },
                    isDefault = obj.optBoolean("isDefault", false),
                    threadMode = obj.optString("threadMode", "main").trim().ifEmpty { "main" },
                    hasAvatar = obj.optBoolean("hasAvatar", false),
                    avatarHash = obj.optString("avatarHash", "").trim(),
                    voiceId = obj.optString("voiceId", "").trim(),
                    nativeTts = obj.optBoolean("nativeTts", false),
                )
            }
            parsed.sortedWith(compareByDescending<CodecAgent> { it.isDefault })
        } catch (_: Throwable) {
            emptyList()
        }
    }

    fun toAgentsJson(agents: List<CodecAgent>): String {
        val arr = JSONArray()
        for (agent in agents) {
            arr.put(
                JSONObject()
                    .put("id", agent.id)
                    .put("name", agent.name)
                    .put("displayName", agent.displayName)
                    .put("adapter", agent.adapter)
                    .put("isDefault", agent.isDefault)
                    .put("threadMode", agent.threadMode)
                    .put("hasAvatar", agent.hasAvatar)
                    .put("avatarHash", agent.avatarHash)
                    .put("voiceId", agent.voiceId)
                    .put("nativeTts", agent.nativeTts),
            )
        }
        return arr.toString()
    }

    fun resolveSelectedAgentIndex(agents: List<CodecAgent>, selectedAgentId: String?): Int {
        if (agents.isEmpty()) return -1
        if (!selectedAgentId.isNullOrBlank()) {
            val match = agents.indexOfFirst { it.id == selectedAgentId }
            if (match >= 0) return match
        }
        val defIdx = agents.indexOfFirst { it.isDefault }
        return if (defIdx >= 0) defIdx else 0
    }

    fun stepAgentIndex(currentIndex: Int, delta: Int, count: Int): Int {
        if (count <= 0) return -1
        if (count == 1) return 0
        val start = if (currentIndex in 0 until count) currentIndex else 0
        return Math.floorMod(start + delta, count)
    }

    private fun JSONObject.optCleanString(key: String): String {
        if (isNull(key)) return ""
        val raw = optString(key, "").trim()
        return if (raw.equals("null", ignoreCase = true)) "" else raw
    }

    fun parseTurnEvent(raw: String): CodecTurnEvent? {
        return try {
            val obj = JSONObject(raw)
            val turnId = obj.optCleanString("turnId")
            val event = obj.optCleanString("event")
            if (turnId.isEmpty() || event.isEmpty()) return null
            CodecTurnEvent(
                turnId = turnId,
                agentId = obj.optCleanString("agentId"),
                event = event,
                transcript = obj.optCleanString("transcript"),
                statusText = obj.optCleanString("statusText"),
                replyText = obj.optCleanString("replyText"),
                hasAudio = obj.optBoolean("hasAudio", false),
                streamedAudioChunks = obj.optInt("streamedAudioChunks", 0).coerceAtLeast(0),
                delegated = obj.optBoolean("delegated", false),
                jobId = obj.optCleanString("jobId").ifEmpty { null },
                ttsSource = obj.optCleanString("ttsSource").ifEmpty { null },
                ttsVoiceId = obj.optCleanString("ttsVoiceId").ifEmpty { null },
                ttsError = obj.optCleanString("ttsError").ifEmpty { null },
                error = obj.optCleanString("error").ifEmpty { null },
            )
        } catch (_: Throwable) {
            null
        }
    }
}

object CodecCaptionPaginator {
    /**
     * Splits a spoken reply into word-bounded 2-line subtitle pages and returns
     * the active page for [progress] in 0..1, weighted by page character length.
     */
    fun paginate(fullText: String, maxCharsPerPage: Int = 56): List<String> {
        val cleaned = fullText.trim().replace(Regex("""\s+"""), " ")
        if (cleaned.isEmpty()) return emptyList()
        val limit = maxCharsPerPage.coerceAtLeast(16)
        if (cleaned.length <= limit) return listOf(cleaned)

        val words = cleaned.split(' ')
        val pages = mutableListOf<String>()
        val current = StringBuilder()
        for (word in words) {
            if (current.isEmpty()) {
                current.append(word)
            } else if (current.length + 1 + word.length <= limit) {
                current.append(' ').append(word)
            } else {
                pages += current.toString()
                current.setLength(0)
                current.append(word)
            }
        }
        if (current.isNotEmpty()) {
            pages += current.toString()
        }
        return pages
    }

    fun pageForProgress(fullText: String, progress: Float, maxCharsPerPage: Int = 56): String {
        val pages = paginate(fullText, maxCharsPerPage)
        if (pages.isEmpty()) return ""
        if (pages.size == 1) return pages[0]
        val clamped = progress.coerceIn(0f, 1f)
        val totalWeight = pages.sumOf { it.length.coerceAtLeast(1) }.toFloat()
        val target = clamped * totalWeight
        var seen = 0f
        for (page in pages) {
            seen += page.length.coerceAtLeast(1)
            if (target <= seen) {
                return page
            }
        }
        return pages.last()
    }
}

object CodecTurnReducer {
    fun pushAmplitude(history: List<Float>, nextLevel: Float): List<Float> {
        val clamped = nextLevel.coerceIn(0f, 1f)
        val size = CodecUiState.AMPLITUDE_HISTORY_SIZE
        val base = if (history.size == size) history else List(size) { 0f }
        return base.drop(1) + clamped
    }

    fun applyTurnEvent(state: CodecUiState, event: CodecTurnEvent): CodecUiState {
        val currentTurn = state.activeTurnId
        if (currentTurn == null || event.turnId != currentTurn) {
            return state
        }
        return when (event.event) {
            "connecting" -> state.copy(
                turnState = CodecTurnState.CONNECTING,
                statusText = event.statusText.ifEmpty { "Opening link..." },
                errorMessage = null,
                staticBurstNonce = state.staticBurstNonce + 1,
            )
            "transcript" -> state.copy(
                turnState = CodecTurnState.THINKING,
                transcript = event.transcript.ifEmpty { state.transcript },
                statusText = event.statusText.ifEmpty { "Thinking..." },
                errorMessage = null,
            )
            "status", "tool" -> {
                val cleanStatus = event.statusText.trim().takeUnless { it.isEmpty() || it.equals("null", ignoreCase = true) }
                state.copy(
                    turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                        CodecTurnState.SPEAKING
                    } else {
                        CodecTurnState.THINKING
                    },
                    statusText = cleanStatus ?: state.statusText,
                    errorMessage = null,
                )
            }
            "delta" -> {
                val caption = event.replyText.ifEmpty { state.captionText }
                val targetAgentId = event.agentId.ifEmpty { state.selectedAgentId.orEmpty() }
                val updatedCaptions = if (targetAgentId.isNotEmpty() && caption.isNotEmpty()) {
                    state.captionsByAgent + (targetAgentId to caption)
                } else {
                    state.captionsByAgent
                }
                state.copy(
                    turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                        CodecTurnState.SPEAKING
                    } else {
                        CodecTurnState.THINKING
                    },
                    captionText = caption,
                    captionsByAgent = updatedCaptions,
                    errorMessage = null,
                )
            }
            "done" -> {
                val caption = event.replyText.ifEmpty { state.captionText }
                val transcript = event.transcript.ifEmpty { state.transcript }
                val targetAgentId = event.agentId.ifEmpty { state.selectedAgentId.orEmpty() }
                val updatedCaptions = if (targetAgentId.isNotEmpty() && caption.isNotEmpty()) {
                    state.captionsByAgent + (targetAgentId to caption)
                } else {
                    state.captionsByAgent
                }
                if (event.hasAudio) {
                    state.copy(
                        turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                            CodecTurnState.SPEAKING
                        } else {
                            CodecTurnState.THINKING
                        },
                        awaitingAudioTurnId = event.turnId,
                        lastTurnDelegated = event.delegated,
                        transcript = transcript,
                        captionText = caption,
                        captionsByAgent = updatedCaptions,
                        statusText = if (state.turnState == CodecTurnState.SPEAKING) "" else "Receiving voice...",
                        ttsSource = event.ttsSource ?: state.ttsSource,
                        errorMessage = null,
                    )
                } else {
                    state.copy(
                        turnState = CodecTurnState.IDLE,
                        activeTurnId = null,
                        awaitingAudioTurnId = null,
                        lastTurnDelegated = event.delegated,
                        amplitude = 0f,
                        amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                        transcript = transcript,
                        captionText = caption,
                        captionsByAgent = updatedCaptions,
                        statusText = when {
                            event.delegated -> "Working in background"
                            event.ttsError != null -> "Text only"
                            else -> ""
                        },
                        ttsSource = event.ttsSource ?: state.ttsSource,
                        errorMessage = null,
                    )
                }
            }
            "error" -> state.copy(
                turnState = CodecTurnState.ERROR,
                activeTurnId = null,
                awaitingAudioTurnId = null,
                amplitude = 0f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                statusText = "",
                errorMessage = event.error ?: "Voice turn failed",
            )
            else -> state
        }
    }

    fun selectAgent(state: CodecUiState, agentId: String): CodecUiState {
        if (state.agents.none { it.id == agentId }) return state
        if (state.selectedAgentId == agentId) return state
        val prevId = state.selectedAgentId
        val savedCaptions = if (prevId != null && state.captionText.isNotEmpty()) {
            state.captionsByAgent + (prevId to state.captionText)
        } else {
            state.captionsByAgent
        }
        return state.copy(
            selectedAgentId = agentId,
            captionText = savedCaptions[agentId].orEmpty(),
            captionsByAgent = savedCaptions,
            transcript = "",
            statusText = "",
            errorMessage = null,
            staticBurstNonce = state.staticBurstNonce + 1,
        )
    }
}

object CodecApprovalParser {
    fun formatArgumentsSummary(args: JSONObject?): String {
        if (args == null || args.length() == 0) return ""
        val keys = mutableListOf<String>()
        val iter = args.keys()
        while (iter.hasNext()) {
            val k = iter.next()
            if (k == "dry_run" || k == "operation") continue
            keys += k
        }
        keys.sort()
        val parts = mutableListOf<String>()
        for (k in keys) {
            if (parts.size >= 4) break
            val raw = args.opt(k) ?: continue
            val valueStr = when (raw) {
                is JSONArray -> "[${raw.length()} items]"
                is JSONObject -> "{${raw.length()} fields}"
                else -> raw.toString().replace('\n', ' ').trim()
            }
            if (valueStr.isEmpty()) continue
            val clipped = if (valueStr.length > 48) valueStr.take(45) + "..." else valueStr
            parts += "$k=$clipped"
        }
        return parts.joinToString(" · ")
    }

    private fun JSONObject.optCleanString(key: String, default: String = ""): String {
        if (isNull(key)) return default
        val raw = optString(key, "").trim()
        return if (raw.isEmpty() || raw.equals("null", ignoreCase = true)) default else raw
    }

    fun parseApprovalsJson(raw: String): List<CodecApprovalItem> {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return emptyList()
        return try {
            val arr = JSONArray(trimmed)
            val parsed = mutableListOf<CodecApprovalItem>()
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val id = obj.optCleanString("id")
                if (!CodecRosterParser.isValidId(id)) continue
                val explicitArgs = obj.optCleanString("argumentsSummary")
                val computedArgs = if (explicitArgs.isNotEmpty()) {
                    explicitArgs
                } else {
                    formatArgumentsSummary(obj.optJSONObject("arguments"))
                }
                val title = obj.optCleanString("title").ifEmpty {
                    obj.optCleanString("actionType", "Action")
                }
                val summary = obj.optCleanString("summary").ifEmpty { title }
                parsed += CodecApprovalItem(
                    id = id,
                    kind = obj.optCleanString("kind", "mcp_mutation"),
                    agentId = obj.optCleanString("agentId"),
                    agentName = obj.optCleanString("agentName", "Agent"),
                    title = title,
                    summary = summary,
                    actionType = obj.optCleanString("actionType"),
                    scope = obj.optCleanString("scope"),
                    argumentsSummary = computedArgs,
                    expiresAtMs = obj.optLong("expiresAtMs", 0L),
                    createdAtMs = obj.optLong("createdAtMs", 0L),
                )
            }
            parsed
        } catch (_: Throwable) {
            emptyList()
        }
    }

    fun parseRingJson(raw: String): CodecRingAlert? {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return null
        return try {
            val obj = JSONObject(trimmed)
            val id = obj.optCleanString("id")
            if (!CodecRosterParser.isValidId(id)) return null
            val rawApprovalId = obj.optCleanString("approvalId").ifEmpty { null }
            val approvalId = rawApprovalId?.takeIf { CodecRosterParser.isValidId(it) }
            val title = obj.optCleanString("title", "Incoming Codec")
            val message = obj.optCleanString("message").ifEmpty { title }
            CodecRingAlert(
                id = id,
                agentId = obj.optCleanString("agentId"),
                agentName = obj.optCleanString("agentName", "Agent"),
                reason = obj.optCleanString("reason", "completed_work"),
                title = title,
                message = message,
                approvalId = approvalId,
                audioUrl = obj.optCleanString("audioUrl"),
                audioContentType = obj.optCleanString("audioContentType"),
                chatSessionId = obj.optCleanString("chatSessionId"),
                messageId = obj.optCleanString("messageId"),
                replyText = obj.optCleanString("replyText"),
                priority = obj.optCleanString("priority", "normal"),
                createdAtMs = obj.optLong("createdAtMs", 0L),
            )
        } catch (_: Throwable) {
            null
        }
    }

    fun parseApprovalResultJson(raw: String): CodecApprovalResult? {
        return try {
            val obj = JSONObject(raw)
            val approvalId = obj.optString("approvalId", "").trim()
            if (!CodecRosterParser.isValidId(approvalId)) return null
            CodecApprovalResult(
                approvalId = approvalId,
                ok = obj.optBoolean("ok", false),
                decision = obj.optString("decision", "").trim(),
                status = obj.optString("status", "").trim(),
                message = obj.optString("message", "").trim(),
            )
        } catch (_: Throwable) {
            null
        }
    }

    fun buildDecisionPayload(approvalId: String, decision: WristApprovalDecision): String =
        JSONObject()
            .put("approvalId", approvalId)
            .put("decision", decision.wireValue)
            .put("decidedVia", "watch")
            .toString()

    fun buildRingAckPayload(ringId: String, dismiss: Boolean): String =
        JSONObject()
            .put("ringId", ringId)
            .put("status", if (dismiss) "dismissed" else "acked")
            .toString()

    fun buildRingAnswerPayload(ring: CodecRingAlert): String =
        JSONObject()
            .put("ringId", ring.id)
            .put("agentId", ring.agentId)
            .put("audioUrl", ring.audioUrl)
            .put("audioContentType", ring.audioContentType)
            .put("replyText", ring.replyText.ifEmpty { ring.message })
            .toString()

    fun buildTurnDetachPayload(turnId: String, agentId: String): String =
        JSONObject()
            .put("turnId", turnId)
            .put("agentId", agentId)
            .toString()

    fun toRingJson(ring: CodecRingAlert): String =
        JSONObject()
            .put("id", ring.id)
            .put("agentId", ring.agentId)
            .put("agentName", ring.agentName)
            .put("reason", ring.reason)
            .put("title", ring.title)
            .put("message", ring.message)
            .put("approvalId", ring.approvalId.orEmpty())
            .put("audioUrl", ring.audioUrl)
            .put("audioContentType", ring.audioContentType)
            .put("chatSessionId", ring.chatSessionId)
            .put("messageId", ring.messageId)
            .put("replyText", ring.replyText)
            .put("priority", ring.priority)
            .put("createdAtMs", ring.createdAtMs)
            .toString()
}

object CodecApprovalReducer {
    fun applyPendingApprovals(state: CodecUiState, incoming: List<CodecApprovalItem>): CodecUiState {
        val submittingIds = state.pendingApprovals.filter { it.submitting }.map { it.id }.toSet()
        val merged = incoming.map { item ->
            if (item.id in submittingIds) item.copy(submitting = true) else item
        }
        val nextFocused = state.focusedApprovalId?.takeIf { id -> merged.any { it.id == id } }
        val nextRing = state.activeRing?.let { ring ->
            val linkedId = ring.approvalId
            if (linkedId != null && merged.none { it.id == linkedId }) null else ring
        }
        return state.copy(
            pendingApprovals = merged,
            focusedApprovalId = nextFocused,
            activeRing = nextRing,
        )
    }

    fun applyIncomingRing(state: CodecUiState, ring: CodecRingAlert): CodecUiState {
        val matchedAgent = if (ring.agentId.isNotEmpty() && state.agents.any { it.id == ring.agentId }) {
            ring.agentId
        } else {
            state.selectedAgentId
        }
        return state.copy(
            selectedAgentId = matchedAgent,
            activeRing = ring,
            focusedApprovalId = ring.approvalId ?: state.focusedApprovalId,
            staticBurstNonce = state.staticBurstNonce + 1,
            approvalStatusMessage = null,
        )
    }

    fun markApprovalSubmitting(state: CodecUiState, approvalId: String): CodecUiState {
        val updated = state.pendingApprovals.map { item ->
            if (item.id == approvalId) item.copy(submitting = true) else item
        }
        return state.copy(pendingApprovals = updated, approvalStatusMessage = null)
    }

    fun applyApprovalResult(state: CodecUiState, result: CodecApprovalResult): CodecUiState {
        if (!result.ok) {
            val restored = state.pendingApprovals.map { item ->
                if (item.id == result.approvalId) item.copy(submitting = false) else item
            }
            return state.copy(
                pendingApprovals = restored,
                approvalStatusMessage = result.message.ifEmpty { "Decision failed" },
            )
        }
        val remaining = state.pendingApprovals.filterNot { it.id == result.approvalId }
        val nextRing = if (state.activeRing?.approvalId == result.approvalId) null else state.activeRing
        val nextFocused = if (state.focusedApprovalId == result.approvalId) null else state.focusedApprovalId
        val statusText = result.message.ifEmpty {
            when (result.decision) {
                WristApprovalDecision.ALLOW_ONCE.wireValue -> "Allowed once"
                WristApprovalDecision.DENY.wireValue -> "Denied"
                else -> "Resolved"
            }
        }
        return state.copy(
            pendingApprovals = remaining,
            focusedApprovalId = nextFocused,
            activeRing = nextRing,
            approvalStatusMessage = statusText,
        )
    }

    fun dismissRing(state: CodecUiState, ringId: String): CodecUiState {
        val nextRing = if (state.activeRing?.id == ringId) null else state.activeRing
        return state.copy(activeRing = nextRing)
    }
}
