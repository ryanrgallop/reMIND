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
    val ttsSource: String? = null,
    val ttsVoiceId: String? = null,
    val ttsError: String? = null,
    val error: String? = null,
)

data class CodecUiState(
    val agents: List<CodecAgent> = emptyList(),
    val selectedAgentId: String? = null,
    val turnState: CodecTurnState = CodecTurnState.IDLE,
    val activeTurnId: String? = null,
    val awaitingAudioTurnId: String? = null,
    val amplitude: Float = 0f,
    val amplitudeHistory: List<Float> = List(AMPLITUDE_HISTORY_SIZE) { 0f },
    val listeningStartedAtMs: Long = 0L,
    val transcript: String = "",
    val statusText: String = "",
    val captionText: String = "",
    val ttsSource: String? = null,
    val errorMessage: String? = null,
    val passivePausedForCodec: Boolean = false,
    val avatarRevision: Int = 0,
    val staticBurstNonce: Int = 0,
    val lastSyncedAtMs: Long = 0L,
) {
    val selectedIndex: Int
        get() = CodecRosterParser.resolveSelectedAgentIndex(agents, selectedAgentId)

    val activeAgent: CodecAgent?
        get() = agents.getOrNull(selectedIndex)

    val activeFrequency: String
        get() = CodecRosterParser.frequencyForIndex(selectedIndex)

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

    fun parseTurnEvent(raw: String): CodecTurnEvent? {
        return try {
            val obj = JSONObject(raw)
            val turnId = obj.optString("turnId", "").trim()
            val event = obj.optString("event", "").trim()
            if (turnId.isEmpty() || event.isEmpty()) return null
            CodecTurnEvent(
                turnId = turnId,
                agentId = obj.optString("agentId", "").trim(),
                event = event,
                transcript = obj.optString("transcript", "").trim(),
                statusText = obj.optString("statusText", "").trim(),
                replyText = obj.optString("replyText", "").trim(),
                hasAudio = obj.optBoolean("hasAudio", false),
                ttsSource = obj.optString("ttsSource", "").trim().ifEmpty { null },
                ttsVoiceId = obj.optString("ttsVoiceId", "").trim().ifEmpty { null },
                ttsError = obj.optString("ttsError", "").trim().ifEmpty { null },
                error = obj.optString("error", "").trim().ifEmpty { null },
            )
        } catch (_: Throwable) {
            null
        }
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
        if (currentTurn != null && event.turnId != currentTurn) {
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
            "status", "tool" -> state.copy(
                turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                    CodecTurnState.SPEAKING
                } else {
                    CodecTurnState.THINKING
                },
                statusText = event.statusText.ifEmpty { state.statusText },
                errorMessage = null,
            )
            "delta" -> state.copy(
                turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                    CodecTurnState.SPEAKING
                } else {
                    CodecTurnState.THINKING
                },
                captionText = event.replyText.ifEmpty { state.captionText },
                errorMessage = null,
            )
            "done" -> {
                val caption = event.replyText.ifEmpty { state.captionText }
                val transcript = event.transcript.ifEmpty { state.transcript }
                if (event.hasAudio) {
                    state.copy(
                        turnState = if (state.turnState == CodecTurnState.SPEAKING) {
                            CodecTurnState.SPEAKING
                        } else {
                            CodecTurnState.THINKING
                        },
                        awaitingAudioTurnId = event.turnId,
                        transcript = transcript,
                        captionText = caption,
                        statusText = if (state.turnState == CodecTurnState.SPEAKING) "" else "Receiving voice...",
                        ttsSource = event.ttsSource ?: state.ttsSource,
                        errorMessage = null,
                    )
                } else {
                    state.copy(
                        turnState = CodecTurnState.IDLE,
                        activeTurnId = null,
                        awaitingAudioTurnId = null,
                        amplitude = 0f,
                        amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                        transcript = transcript,
                        captionText = caption,
                        statusText = event.ttsError?.let { "Text only" } ?: "",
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
}
