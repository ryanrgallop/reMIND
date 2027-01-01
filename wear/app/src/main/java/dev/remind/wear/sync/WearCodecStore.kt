package dev.remind.wear.sync

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

object WearCodecStore {
    private const val PREFS_NAME = "remind_wear_codec_prefs"
    private const val KEY_AGENTS_JSON = "codec_agents_json"
    private const val KEY_SELECTED_AGENT_ID = "codec_selected_agent_id"
    private const val KEY_AGENTS_UPDATED_AT = "codec_agents_updated_at_ms"
    private const val KEY_INPUT_MODE = "codec_input_mode"
    private const val KEY_ACTIVE_RING_JSON = "codec_active_ring_json"
    private const val ACTIVE_RING_TTL_MS = 30L * 60L * 1000L

    private val _state = MutableStateFlow(CodecUiState())
    val state: StateFlow<CodecUiState> = _state.asStateFlow()

    fun init(context: Context) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val rawJson = prefs.getString(KEY_AGENTS_JSON, "").orEmpty()
        val selected = prefs.getString(KEY_SELECTED_AGENT_ID, null)
        val updatedAt = prefs.getLong(KEY_AGENTS_UPDATED_AT, 0L)
        val inputMode = CodecInputMode.fromWire(prefs.getString(KEY_INPUT_MODE, null))
        val agents = CodecRosterParser.parseAgentsJson(rawJson)
        val resolvedId = agents.getOrNull(CodecRosterParser.resolveSelectedAgentIndex(agents, selected))?.id
        val savedRingRaw = prefs.getString(KEY_ACTIVE_RING_JSON, "").orEmpty()
        val restoredRing = CodecApprovalParser.parseRingJson(savedRingRaw)?.takeIf { ring ->
            ring.createdAtMs <= 0L || (System.currentTimeMillis() - ring.createdAtMs) <= ACTIVE_RING_TTL_MS
        }
        if (savedRingRaw.isNotEmpty() && restoredRing == null) {
            prefs.edit().remove(KEY_ACTIVE_RING_JSON).apply()
        }
        _state.update {
            it.copy(
                agents = agents,
                selectedAgentId = restoredRing?.agentId?.takeIf { aid -> agents.any { a -> a.id == aid } } ?: resolvedId,
                inputMode = inputMode,
                activeRing = it.activeRing ?: restoredRing,
                lastSyncedAtMs = updatedAt,
            )
        }
    }

    fun toggleInputMode(context: Context): CodecInputMode {
        val next = _state.value.inputMode.toggled()
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_INPUT_MODE, next.wireValue)
            .apply()
        _state.update { it.copy(inputMode = next, errorMessage = null) }
        return next
    }

    fun applyRoster(context: Context, agentsJson: String, updatedAtMs: Long = System.currentTimeMillis()): Boolean {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val prevUpdated = prefs.getLong(KEY_AGENTS_UPDATED_AT, 0L)
        if (updatedAtMs < prevUpdated) {
            return false
        }
        val agents = CodecRosterParser.parseAgentsJson(agentsJson)
        val currentSelected = _state.value.selectedAgentId ?: prefs.getString(KEY_SELECTED_AGENT_ID, null)
        val resolvedId = agents.getOrNull(CodecRosterParser.resolveSelectedAgentIndex(agents, currentSelected))?.id
        prefs.edit()
            .putString(KEY_AGENTS_JSON, CodecRosterParser.toAgentsJson(agents))
            .putString(KEY_SELECTED_AGENT_ID, resolvedId)
            .putLong(KEY_AGENTS_UPDATED_AT, updatedAtMs)
            .apply()
        val validIds = agents.map { it.id }.toSet()
        WearPortraitCache.prune(context, validIds)
        _state.update {
            val prunedCaptions = it.captionsByAgent.filterKeys { id -> id in validIds }
            val nextCaption = if (resolvedId != null && resolvedId == it.selectedAgentId) {
                it.captionText
            } else {
                resolvedId?.let { id -> prunedCaptions[id] }.orEmpty()
            }
            it.copy(
                agents = agents,
                selectedAgentId = resolvedId,
                captionText = nextCaption,
                captionsByAgent = prunedCaptions,
                lastSyncedAtMs = updatedAtMs,
            )
        }
        return true
    }

    fun selectAgent(context: Context, agentId: String) {
        val current = _state.value
        if (current.agents.none { it.id == agentId }) return
        if (current.selectedAgentId == agentId) return
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_SELECTED_AGENT_ID, agentId)
            .apply()
        _state.update { CodecTurnReducer.selectAgent(it, agentId) }
    }

    fun stepAgent(context: Context, delta: Int) {
        val current = _state.value
        if (current.agents.size <= 1) return
        val nextIdx = CodecRosterParser.stepAgentIndex(current.selectedIndex, delta, current.agents.size)
        val target = current.agents.getOrNull(nextIdx) ?: return
        selectAgent(context, target.id)
    }

    fun onAvatarCached() {
        _state.update { it.copy(avatarRevision = it.avatarRevision + 1) }
    }

    fun setPassivePaused(paused: Boolean) {
        _state.update { it.copy(passivePausedForCodec = paused) }
    }

    fun beginListening(turnId: String, agentId: String, passivePaused: Boolean) {
        _state.update {
            it.copy(
                selectedAgentId = agentId,
                turnState = CodecTurnState.LISTENING,
                activeTurnId = turnId,
                awaitingAudioTurnId = null,
                speechDetected = false,
                lastTurnDelegated = false,
                listeningStartedAtMs = System.currentTimeMillis(),
                amplitude = 0.08f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                transcript = "",
                statusText = if (it.inputMode == CodecInputMode.HANDS_FREE_VAD) {
                    "Listening..."
                } else {
                    "Transmitting..."
                },
                captionText = "",
                errorMessage = null,
                passivePausedForCodec = passivePaused,
                staticBurstNonce = it.staticBurstNonce + 1,
            )
        }
    }

    fun markSpeechDetected(turnId: String) {
        _state.update {
            if (it.activeTurnId != turnId || it.turnState != CodecTurnState.LISTENING || it.speechDetected) {
                return@update it
            }
            it.copy(speechDetected = true, statusText = "Hearing you...")
        }
    }

    fun updatePlaybackFrame(level: Float, progress: Float) {
        _state.update {
            it.copy(
                amplitude = level.coerceIn(0f, 1f),
                amplitudeHistory = CodecTurnReducer.pushAmplitude(it.amplitudeHistory, level),
                playbackProgress = progress.coerceIn(0f, 1f),
            )
        }
    }

    fun updateAmplitude(level: Float) {
        _state.update {
            it.copy(
                amplitude = level.coerceIn(0f, 1f),
                amplitudeHistory = CodecTurnReducer.pushAmplitude(it.amplitudeHistory, level),
            )
        }
    }

    fun onAudioUploading(turnId: String) {
        _state.update {
            if (it.activeTurnId != turnId) return@update it
            it.copy(
                turnState = CodecTurnState.CONNECTING,
                amplitude = 0f,
                statusText = "Opening Codec...",
                staticBurstNonce = it.staticBurstNonce + 1,
            )
        }
    }

    fun applyTurnEvent(event: CodecTurnEvent) {
        _state.update { CodecTurnReducer.applyTurnEvent(it, event) }
    }

    fun onPlaybackStarted(turnId: String): Boolean {
        var accepted = false
        _state.update {
            val matches = it.activeTurnId == turnId || it.awaitingAudioTurnId == turnId
            if (!matches) return@update it
            accepted = true
            it.copy(
                turnState = CodecTurnState.SPEAKING,
                activeTurnId = turnId,
                awaitingAudioTurnId = null,
                playbackProgress = 0f,
                statusText = "",
                errorMessage = null,
            )
        }
        return accepted
    }

    fun onPlaybackFinished(turnId: String) {
        _state.update {
            if (it.activeTurnId != null && it.activeTurnId != turnId) return@update it
            it.copy(
                turnState = CodecTurnState.IDLE,
                activeTurnId = null,
                awaitingAudioTurnId = null,
                amplitude = 0f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                playbackProgress = 0f,
                statusText = "",
                passivePausedForCodec = false,
            )
        }
    }

    fun onTurnError(turnId: String?, message: String) {
        _state.update {
            if (turnId != null && it.activeTurnId != null && it.activeTurnId != turnId) {
                return@update it
            }
            it.copy(
                turnState = CodecTurnState.ERROR,
                activeTurnId = null,
                awaitingAudioTurnId = null,
                amplitude = 0f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                statusText = "",
                errorMessage = message,
                passivePausedForCodec = false,
            )
        }
    }

    fun resetToIdle(clearCaption: Boolean = false) {
        _state.update {
            val updatedCaptions = if (clearCaption && it.selectedAgentId != null) {
                it.captionsByAgent - it.selectedAgentId
            } else {
                it.captionsByAgent
            }
            it.copy(
                turnState = CodecTurnState.IDLE,
                activeTurnId = null,
                awaitingAudioTurnId = null,
                speechDetected = false,
                amplitude = 0f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                playbackProgress = 0f,
                statusText = "",
                errorMessage = null,
                captionText = if (clearCaption) "" else it.captionText,
                captionsByAgent = updatedCaptions,
                passivePausedForCodec = false,
            )
        }
    }

    fun detachToBackground() {
        _state.update {
            val msg = "Working in background · will ring"
            val updatedCaptions = if (it.selectedAgentId != null) {
                it.captionsByAgent + (it.selectedAgentId to msg)
            } else {
                it.captionsByAgent
            }
            it.copy(
                turnState = CodecTurnState.IDLE,
                activeTurnId = null,
                awaitingAudioTurnId = null,
                speechDetected = false,
                amplitude = 0f,
                amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f },
                statusText = "",
                errorMessage = null,
                captionText = msg,
                captionsByAgent = updatedCaptions,
                passivePausedForCodec = false,
            )
        }
    }

    fun beginAwaitingRingAudio(
        turnId: String,
        agentId: String,
        caption: String,
        passivePaused: Boolean,
    ) {
        _state.update {
            val targetId = if (agentId.isNotEmpty() && it.agents.any { a -> a.id == agentId }) {
                agentId
            } else {
                it.selectedAgentId
            }
            val updatedCaptions = if (targetId != null && caption.isNotEmpty()) {
                it.captionsByAgent + (targetId to caption)
            } else {
                it.captionsByAgent
            }
            it.copy(
                selectedAgentId = targetId,
                activeRing = null,
                turnState = CodecTurnState.CONNECTING,
                activeTurnId = turnId,
                awaitingAudioTurnId = turnId,
                speechDetected = false,
                lastTurnDelegated = false,
                amplitude = 0f,
                statusText = "Answering...",
                captionText = caption,
                captionsByAgent = updatedCaptions,
                errorMessage = null,
                passivePausedForCodec = passivePaused,
                staticBurstNonce = it.staticBurstNonce + 1,
            )
        }
    }

    fun applyPendingApprovals(approvalsJson: String): List<CodecApprovalItem> {
        val parsed = CodecApprovalParser.parseApprovalsJson(approvalsJson)
        val prevIds = _state.value.pendingApprovals.map { it.id }.toSet()
        _state.update { CodecApprovalReducer.applyPendingApprovals(it, parsed) }
        return parsed.filter { it.id !in prevIds }
    }

    fun onIncomingRing(ring: CodecRingAlert, context: Context? = null) {
        if (context != null) {
            context.applicationContext
                .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_ACTIVE_RING_JSON, CodecApprovalParser.toRingJson(ring))
                .apply()
        }
        _state.update { CodecApprovalReducer.applyIncomingRing(it, ring) }
    }

    fun restoreRingIfMissing(context: Context, ring: CodecRingAlert) {
        if (_state.value.activeRing?.id == ring.id) return
        onIncomingRing(ring, context)
    }

    fun clearPersistedRing(context: Context) {
        context.applicationContext
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_ACTIVE_RING_JSON)
            .apply()
    }

    fun focusApproval(approvalId: String?) {
        _state.update { it.copy(focusedApprovalId = approvalId) }
    }

    fun markApprovalSubmitting(approvalId: String) {
        _state.update { CodecApprovalReducer.markApprovalSubmitting(it, approvalId) }
    }

    fun applyApprovalResult(result: CodecApprovalResult) {
        _state.update { CodecApprovalReducer.applyApprovalResult(it, result) }
    }

    fun dismissRing(ringId: String, context: Context? = null) {
        if (context != null) {
            clearPersistedRing(context)
        }
        _state.update { CodecApprovalReducer.dismissRing(it, ringId) }
    }

    fun clearApprovalStatus() {
        _state.update { it.copy(approvalStatusMessage = null) }
    }
}
