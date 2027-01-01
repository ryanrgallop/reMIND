package dev.remind.wear.sync

import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import com.google.android.gms.wearable.Asset
import com.google.android.gms.wearable.ChannelClient
import com.google.android.gms.wearable.DataMap
import com.google.android.gms.wearable.DataMapItem
import com.google.android.gms.wearable.Wearable
import dev.remind.wear.audio.CodecAudioPlayer
import dev.remind.wear.audio.CodecAudioRecorder
import dev.remind.wear.audio.RecordedUtterance
import dev.remind.wear.audio.WearRecorderService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.tasks.await
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileInputStream
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean

object WearCodecBridge {
    private const val TAG = "RemindWearCodec"

    const val PATH_CODEC_AGENTS_DATA = "/remind/codec/agents"
    const val PATH_CODEC_AVATAR_DATA_PREFIX = "/remind/codec/avatar/"
    const val PATH_CODEC_SYNC_REQUEST = "/remind/codec/sync-request"
    const val PATH_CODEC_TURN_AUDIO_PREFIX = "/remind/codec/turn-audio/"
    const val PATH_CODEC_TURN_EVENT = "/remind/codec/turn-event"
    const val PATH_CODEC_TURN_CANCEL = "/remind/codec/turn-cancel"
    const val PATH_CODEC_TURN_DETACH = "/remind/codec/turn-detach"
    const val PATH_CODEC_WARM = "/remind/codec/warm"
    const val PATH_CODEC_REPLY_AUDIO_PREFIX = "/remind/codec/reply-audio/"
    const val PATH_CODEC_REPLY_CHUNK_PREFIX = "/remind/codec/reply-chunk/"
    const val PATH_CODEC_APPROVALS_DATA = "/remind/codec/approvals"
    const val PATH_CODEC_RING = "/remind/codec/ring"
    const val PATH_CODEC_RING_ACK = "/remind/codec/ring-ack"
    const val PATH_CODEC_RING_ANSWER = "/remind/codec/ring-answer"
    const val PATH_CODEC_APPROVAL_DECISION = "/remind/codec/approval-decision"
    const val PATH_CODEC_APPROVAL_RESULT = "/remind/codec/approval-result"

    private const val TURN_TIMEOUT_MS = 90_000L
    private const val CHUNK_WAIT_TIMEOUT_MS = 20_000L
    private const val AUTO_REARM_DELAY_MS = 150L
    private const val WARM_DEBOUNCE_MS = 45_000L
    private const val MAX_AVATAR_READ_BYTES = 512 * 1024

    data class ReplyAudioMeta(
        val turnId: String,
        val ext: String,
    )

    data class ReplyChunkMeta(
        val turnId: String,
        val chunkIndex: Int,
        val isFinal: Boolean,
        val ext: String,
    )

    private data class PendingReplyReceive(
        val turnId: String,
        val chunkMeta: ReplyChunkMeta?,
        val partFile: File,
    )

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val pendingReplies = ConcurrentHashMap<String, PendingReplyReceive>()
    private val chunkQueue = CodecAudioChunkQueue()
    private val lastWarmAtMs = ConcurrentHashMap<String, Long>()
    private val passiveGateHeld = AtomicBoolean(false)

    @Volatile
    private var activeRecorder: CodecAudioRecorder? = null
    @Volatile
    private var activePlayer: CodecAudioPlayer? = null
    @Volatile
    private var turnTimeoutJob: Job? = null
    @Volatile
    private var chunkWaitTimeoutJob: Job? = null
    @Volatile
    private var rearmJob: Job? = null
    @Volatile
    private var codecScreenOpen = false
    @Volatile
    private var continuousCallActive = false
    @Volatile
    private var pendingStartTurnId: String? = null

    fun setCodecScreenOpen(open: Boolean) {
        codecScreenOpen = open
        if (!open) {
            continuousCallActive = false
            pendingStartTurnId = null
            rearmJob?.cancel()
            rearmJob = null
        }
    }

    private fun pulseHaptic(context: Context, strong: Boolean = false) {
        try {
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                (context.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            } ?: return
            if (!vibrator.hasVibrator()) return
            val durationMs = if (strong) 38L else 22L
            val amplitude = if (strong) 180 else 115
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vibrator.vibrate(VibrationEffect.createOneShot(durationMs, amplitude))
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(durationMs)
            }
        } catch (_: Throwable) {
        }
    }

    fun parseReplyAudioPath(path: String): ReplyAudioMeta? {
        if (!path.startsWith(PATH_CODEC_REPLY_AUDIO_PREFIX)) return null
        val tail = path.removePrefix(PATH_CODEC_REPLY_AUDIO_PREFIX)
        val parts = tail.split('/')
        if (parts.size != 2) return null
        val turnId = parts[0].trim()
        val ext = parts[1].trim().lowercase()
        if (!CodecRosterParser.isValidId(turnId)) return null
        if (ext != "mp3" && ext != "wav" && ext != "ogg") return null
        return ReplyAudioMeta(turnId = turnId, ext = ext)
    }

    fun parseReplyChunkPath(path: String): ReplyChunkMeta? {
        if (!path.startsWith(PATH_CODEC_REPLY_CHUNK_PREFIX)) return null
        val tail = path.removePrefix(PATH_CODEC_REPLY_CHUNK_PREFIX)
        val parts = tail.split('/')
        if (parts.size != 4) return null
        val turnId = parts[0].trim()
        val chunkIndex = parts[1].trim().toIntOrNull() ?: return null
        val finalFlag = parts[2].trim()
        val ext = parts[3].trim().lowercase()
        if (!CodecRosterParser.isValidId(turnId)) return null
        if (chunkIndex < 0 || chunkIndex > 999) return null
        if (finalFlag != "0" && finalFlag != "1") return null
        if (ext != "mp3" && ext != "wav" && ext != "ogg") return null
        return ReplyChunkMeta(
            turnId = turnId,
            chunkIndex = chunkIndex,
            isFinal = finalFlag == "1",
            ext = ext,
        )
    }

    fun launchWarmAgent(context: Context, agentId: String?) {
        val cleanId = agentId?.trim().orEmpty()
        if (cleanId.isEmpty() || !CodecRosterParser.isValidId(cleanId)) return
        val now = System.currentTimeMillis()
        val prev = lastWarmAtMs[cleanId] ?: 0L
        if (now - prev < WARM_DEBOUNCE_MS) return
        lastWarmAtMs[cleanId] = now
        val appContext = context.applicationContext
        scope.launch {
            val phone = WearSyncManager.refreshPhoneConnection(appContext) ?: return@launch
            val payload = JSONObject().put("agentId", cleanId).toString().toByteArray(Charsets.UTF_8)
            try {
                Wearable.getMessageClient(appContext)
                    .sendMessage(phone.id, PATH_CODEC_WARM, payload)
                    .await()
            } catch (t: Throwable) {
                Log.d(TAG, "Warm agent ping skipped ($cleanId): ${t.message}")
            }
        }
    }

    fun buildTurnAudioPath(turnId: String, agentId: String, ext: String): String =
        "$PATH_CODEC_TURN_AUDIO_PREFIX$turnId/$agentId/$ext"

    fun launchSyncAgents(context: Context) {
        val appContext = context.applicationContext
        scope.launch {
            hydrateFromDataClient(appContext)
            requestAgentSyncFromPhone(appContext)
        }
    }

    private suspend fun hydrateFromDataClient(context: Context) = withContext(Dispatchers.IO) {
        try {
            val items = Wearable.getDataClient(context).dataItems.await()
            try {
                for (item in items) {
                    val path = item.uri.path ?: continue
                    if (path == PATH_CODEC_AGENTS_DATA ||
                        path == PATH_CODEC_APPROVALS_DATA ||
                        path.startsWith(PATH_CODEC_AVATAR_DATA_PREFIX)
                    ) {
                        val map = DataMapItem.fromDataItem(item).dataMap
                        handleDataMap(context, path, map)
                    }
                }
            } finally {
                items.release()
            }
        } catch (t: Throwable) {
            Log.w(TAG, "hydrateFromDataClient failed: ${t.message}")
        }
    }

    private suspend fun requestAgentSyncFromPhone(context: Context) = withContext(Dispatchers.IO) {
        val phone = WearSyncManager.refreshPhoneConnection(context) ?: return@withContext
        try {
            Wearable.getMessageClient(context)
                .sendMessage(phone.id, PATH_CODEC_SYNC_REQUEST, ByteArray(0))
                .await()
        } catch (t: Throwable) {
            Log.w(TAG, "requestAgentSyncFromPhone failed: ${t.message}")
        }
    }

    fun launchHandleDataMap(context: Context, path: String, dataMap: DataMap) {
        val appContext = context.applicationContext
        scope.launch { handleDataMap(appContext, path, dataMap) }
    }

    suspend fun handleDataMap(context: Context, path: String, dataMap: DataMap) = withContext(Dispatchers.IO) {
        when {
            path == PATH_CODEC_AGENTS_DATA -> {
                val json = dataMap.getString("agentsJson").orEmpty()
                val updatedAt = dataMap.getLong("updatedAtMs", System.currentTimeMillis())
                WearCodecStore.applyRoster(context, json, updatedAt)
            }
            path == PATH_CODEC_APPROVALS_DATA -> {
                val json = dataMap.getString("approvalsJson").orEmpty()
                val newlyAdded = WearCodecStore.applyPendingApprovals(json)
                if (newlyAdded.isNotEmpty() && WearCodecStore.state.value.activeRing == null) {
                    WearCodecRingNotifier.buzzWrist(context, urgent = true)
                }
            }
            path.startsWith(PATH_CODEC_AVATAR_DATA_PREFIX) -> {
                val agentId = path.removePrefix(PATH_CODEC_AVATAR_DATA_PREFIX).trim()
                if (!CodecRosterParser.isValidId(agentId)) return@withContext
                val avatarHash = dataMap.getString("avatarHash").orEmpty().trim()
                val asset: Asset = dataMap.getAsset("avatarAsset") ?: return@withContext
                val dir = WearPortraitCache.cacheDir(context)
                if (avatarHash.isNotEmpty() &&
                    WearPortraitCache.readHash(dir, agentId) == avatarHash &&
                    WearPortraitCache.avatarFile(dir, agentId)?.isFile == true
                ) {
                    return@withContext
                }
                val pngBytes = readAssetBytes(context, asset) ?: return@withContext
                if (WearPortraitCache.save(context, agentId, pngBytes, avatarHash)) {
                    WearCodecStore.onAvatarCached()
                }
            }
        }
    }

    private suspend fun readAssetBytes(context: Context, asset: Asset): ByteArray? = withContext(Dispatchers.IO) {
        try {
            val fdResult = Wearable.getDataClient(context).getFdForAsset(asset).await()
            fdResult.inputStream.use { input ->
                val out = ByteArrayOutputStream()
                val buf = ByteArray(8 * 1024)
                var total = 0
                while (true) {
                    val read = input.read(buf)
                    if (read <= 0) break
                    total += read
                    if (total > MAX_AVATAR_READ_BYTES) {
                        Log.w(TAG, "Avatar asset exceeded size cap")
                        return@withContext null
                    }
                    out.write(buf, 0, read)
                }
                out.toByteArray()
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Failed reading avatar asset: ${t.message}")
            null
        }
    }

    fun startPushToTalk(context: Context, fromAutoRearm: Boolean = false) {
        val appContext = context.applicationContext
        val agent = WearCodecStore.state.value.activeAgent
        if (agent == null) {
            WearCodecStore.onTurnError(null, "No agent configured on phone")
            launchSyncAgents(appContext)
            return
        }
        val currentState = WearCodecStore.state.value.turnState
        if (currentState == CodecTurnState.LISTENING || pendingStartTurnId != null) return

        rearmJob?.cancel()
        rearmJob = null
        WearCodecRingNotifier.stopRinging(appContext)
        if (!fromAutoRearm) {
            codecScreenOpen = true
            stopPlaybackAndCancelInternal(appContext, notifyPhone = true)
        } else {
            // Keep the passive recorder gate held across continuous turns so WearRecorderService
            // never races AudioRecord for the watch microphone.
            turnTimeoutJob?.cancel()
            turnTimeoutJob = null
            activeRecorder?.cancel()
            activeRecorder = null
        }

        val vadAutoStop = WearCodecStore.state.value.inputMode == CodecInputMode.HANDS_FREE_VAD
        continuousCallActive = vadAutoStop
        val turnId = "turn_${System.currentTimeMillis()}_${UUID.randomUUID().toString().take(8)}"
        resetChunkQueue(turnId)
        pendingStartTurnId = turnId

        scope.launch {
            val pausedPassive = acquirePassiveGate()
            // Pulse haptic BEFORE opening AudioRecord so chassis vibration never leaks into VAD.
            pulseHaptic(appContext, strong = !fromAutoRearm)
            delay(120L)
            val aborted = !codecScreenOpen ||
                pendingStartTurnId != turnId ||
                (fromAutoRearm && !continuousCallActive)
            if (aborted) {
                if (pendingStartTurnId == turnId) {
                    pendingStartTurnId = null
                }
                releasePassiveGate()
                return@launch
            }
            val recorder = CodecAudioRecorder(appContext)
            activeRecorder = recorder
            pendingStartTurnId = null
            WearCodecStore.beginListening(turnId, agent.id, passivePaused = pausedPassive)

            val started = recorder.start(
                turnId = turnId,
                vadAutoStop = vadAutoStop,
                onAmplitude = { level -> WearCodecStore.updateAmplitude(level) },
                onSpeechDetected = { WearCodecStore.markSpeechDetected(turnId) },
                onAutoStopped = { utterance, timedOutNoSpeech ->
                    scope.launch {
                        if (activeRecorder === recorder) {
                            activeRecorder = null
                        }
                        if (timedOutNoSpeech) {
                            Log.i(TAG, "Turn $turnId no-speech timeout (fromAutoRearm=$fromAutoRearm)")
                            continuousCallActive = false
                            releasePassiveGate()
                            if (fromAutoRearm) {
                                WearCodecStore.resetToIdle(clearCaption = false)
                            } else {
                                WearCodecStore.onTurnError(turnId, "No speech heard")
                            }
                        } else {
                            submitUtterance(appContext, turnId, agent.id, utterance)
                        }
                    }
                },
            )
            if (!started) {
                Log.w(TAG, "CodecAudioRecorder failed to start for turn=$turnId")
                activeRecorder = null
                continuousCallActive = false
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, "Watch mic busy or unavailable")
            }
        }
    }

    fun interruptAndListen(context: Context) {
        val appContext = context.applicationContext
        rearmJob?.cancel()
        rearmJob = null
        activePlayer?.stop()
        startPushToTalk(appContext, fromAutoRearm = false)
    }

    fun finishPushToTalk(context: Context) {
        val appContext = context.applicationContext
        val state = WearCodecStore.state.value
        val turnId = state.activeTurnId ?: return
        val agentId = state.activeAgent?.id ?: return
        val recorder = activeRecorder ?: return
        if (state.turnState != CodecTurnState.LISTENING) return

        scope.launch {
            val utterance = recorder.stop()
            if (activeRecorder === recorder) {
                activeRecorder = null
            }
            submitUtterance(appContext, turnId, agentId, utterance)
        }
    }

    fun cancelActiveTurn(context: Context) {
        val appContext = context.applicationContext
        continuousCallActive = false
        rearmJob?.cancel()
        rearmJob = null
        WearCodecRingNotifier.stopRinging(appContext)
        stopPlaybackAndCancelInternal(appContext, notifyPhone = true)
        WearCodecStore.resetToIdle(clearCaption = false)
    }

    fun detachActiveTurn(context: Context) {
        val appContext = context.applicationContext
        continuousCallActive = false
        rearmJob?.cancel()
        rearmJob = null
        val current = WearCodecStore.state.value
        val prevTurnId = current.activeTurnId
        val agentId = current.activeAgent?.id ?: current.selectedAgentId.orEmpty()
        turnTimeoutJob?.cancel()
        turnTimeoutJob = null
        resetChunkQueue(null)
        activeRecorder?.cancel()
        activeRecorder = null
        activePlayer?.stop()
        releasePassiveGate()
        WearCodecStore.detachToBackground()
        if (prevTurnId != null) {
            scope.launch {
                val phone = WearSyncManager.refreshPhoneConnection(appContext) ?: return@launch
                val payload = CodecApprovalParser.buildTurnDetachPayload(prevTurnId, agentId)
                    .toByteArray(Charsets.UTF_8)
                try {
                    Wearable.getMessageClient(appContext)
                        .sendMessage(phone.id, PATH_CODEC_TURN_DETACH, payload)
                        .await()
                } catch (_: Throwable) {
                }
            }
        }
    }

    fun onCodecScreenClosed(context: Context) {
        val appContext = context.applicationContext
        val state = WearCodecStore.state.value
        if (state.turnState == CodecTurnState.THINKING || state.turnState == CodecTurnState.CONNECTING) {
            continuousCallActive = false
            detachActiveTurn(appContext)
            return
        }
        continuousCallActive = false
        stopPlaybackAndCancelInternal(appContext, notifyPhone = true)
        WearCodecStore.resetToIdle(clearCaption = false)
    }

    private fun stopPlaybackAndCancelInternal(context: Context, notifyPhone: Boolean) {
        val prevTurnId = WearCodecStore.state.value.activeTurnId
        pendingStartTurnId = null
        turnTimeoutJob?.cancel()
        turnTimeoutJob = null
        resetChunkQueue(null)
        activeRecorder?.cancel()
        activeRecorder = null
        activePlayer?.stop()
        releasePassiveGate()
        if (notifyPhone && prevTurnId != null) {
            scope.launch {
                val phone = WearSyncManager.refreshPhoneConnection(context) ?: return@launch
                val payload = JSONObject().put("turnId", prevTurnId).toString().toByteArray(Charsets.UTF_8)
                try {
                    Wearable.getMessageClient(context)
                        .sendMessage(phone.id, PATH_CODEC_TURN_CANCEL, payload)
                        .await()
                } catch (_: Throwable) {
                }
            }
        }
    }

    private suspend fun submitUtterance(
        context: Context,
        turnId: String,
        agentId: String,
        utterance: RecordedUtterance?,
    ) {
        if (WearCodecStore.state.value.activeTurnId != turnId) {
            utterance?.file?.delete()
            return
        }
        if (utterance == null || !utterance.file.isFile || utterance.file.length() <= 0L) {
            Log.w(TAG, "submitUtterance empty/short for turn=$turnId; returning to idle")
            continuousCallActive = false
            releasePassiveGate()
            WearCodecStore.resetToIdle(clearCaption = false)
            return
        }

        Log.i(TAG, "Submitting turn=$turnId ext=${utterance.ext} bytes=${utterance.file.length()} durationMs=${utterance.durationMs}")
        WearCodecStore.onAudioUploading(turnId)
        val phone = WearSyncManager.refreshPhoneConnection(context)
        if (phone == null) {
            utterance.file.delete()
            releasePassiveGate()
            WearCodecStore.onTurnError(turnId, "Phone not connected")
            return
        }

        val sent = streamFileOverChannel(
            context = context,
            nodeId = phone.id,
            path = buildTurnAudioPath(turnId, agentId, utterance.ext),
            file = utterance.file,
        )
        utterance.file.delete()

        if (!sent) {
            releasePassiveGate()
            WearCodecStore.onTurnError(turnId, "Failed sending audio to phone")
            return
        }

        startTurnTimeout(turnId)
    }

    private suspend fun streamFileOverChannel(
        context: Context,
        nodeId: String,
        path: String,
        file: File,
    ): Boolean = withContext(Dispatchers.IO) {
        val channelClient = Wearable.getChannelClient(context)
        val channel = try {
            channelClient.openChannel(nodeId, path).await()
        } catch (t: Throwable) {
            Log.w(TAG, "openChannel failed ($path): ${t.message}")
            return@withContext false
        }
        try {
            val out = channelClient.getOutputStream(channel).await()
            out.use { stream ->
                FileInputStream(file).use { input ->
                    val buf = ByteArray(16 * 1024)
                    while (true) {
                        val read = input.read(buf)
                        if (read <= 0) break
                        stream.write(buf, 0, read)
                    }
                    stream.flush()
                }
            }
            true
        } catch (t: Throwable) {
            Log.w(TAG, "streamFileOverChannel failed ($path): ${t.message}")
            false
        } finally {
            try {
                channelClient.close(channel).await()
            } catch (_: Throwable) {
            }
        }
    }

    private fun startTurnTimeout(turnId: String) {
        turnTimeoutJob?.cancel()
        turnTimeoutJob = scope.launch {
            delay(TURN_TIMEOUT_MS)
            if (WearCodecStore.state.value.activeTurnId == turnId) {
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, "Codec link timed out")
            }
        }
    }

    fun handleIncomingTurnEvent(context: Context, payloadJson: String) {
        val event = CodecRosterParser.parseTurnEvent(payloadJson) ?: return
        WearCodecStore.applyTurnEvent(event)
        when (event.event) {
            "connecting", "transcript", "status", "delta" -> {
                if (WearCodecStore.state.value.activeTurnId == event.turnId) {
                    startTurnTimeout(event.turnId)
                }
            }
            "done" -> {
                if (!event.hasAudio) {
                    turnTimeoutJob?.cancel()
                    turnTimeoutJob = null
                    resetChunkQueue(null)
                    releasePassiveGate()
                } else {
                    if (event.streamedAudioChunks > 0) {
                        when (chunkQueue.onTurnDone(event.turnId, event.streamedAudioChunks)) {
                            ChunkQueueAction.AllFinished -> {
                                finishPlaybackAndRearm(context.applicationContext, event.turnId)
                            }
                            else -> {
                                if (WearCodecStore.state.value.activeTurnId == event.turnId) {
                                    startTurnTimeout(event.turnId)
                                }
                            }
                        }
                    } else if (WearCodecStore.state.value.activeTurnId == event.turnId) {
                        startTurnTimeout(event.turnId)
                    }
                }
            }
            "error" -> {
                turnTimeoutJob?.cancel()
                turnTimeoutJob = null
                resetChunkQueue(null)
                releasePassiveGate()
            }
        }
    }

    fun handleIncomingRing(context: Context, payloadJson: String) {
        val ring = CodecApprovalParser.parseRingJson(payloadJson) ?: return
        val appContext = context.applicationContext
        WearCodecStore.onIncomingRing(ring, appContext)
        WearCodecRingNotifier.notifyRing(appContext, ring)
        launchSyncAgents(appContext)
    }

    fun handleApprovalResult(context: Context, payloadJson: String) {
        val result = CodecApprovalParser.parseApprovalResultJson(payloadJson) ?: return
        WearCodecStore.applyApprovalResult(result)
        if (result.ok) {
            WearCodecRingNotifier.cancelRingNotification(context.applicationContext)
        }
    }

    fun submitApprovalDecision(
        context: Context,
        approvalId: String,
        decision: WristApprovalDecision,
    ) {
        val appContext = context.applicationContext
        if (!CodecRosterParser.isValidId(approvalId)) return
        WearCodecStore.markApprovalSubmitting(approvalId)
        val payload = CodecApprovalParser.buildDecisionPayload(approvalId, decision)
            .toByteArray(Charsets.UTF_8)
        scope.launch {
            val phone = WearSyncManager.refreshPhoneConnection(appContext)
            if (phone == null) {
                WearCodecStore.applyApprovalResult(
                    CodecApprovalResult(
                        approvalId = approvalId,
                        ok = false,
                        decision = decision.wireValue,
                        message = "Phone not connected",
                    ),
                )
                return@launch
            }
            try {
                Wearable.getMessageClient(appContext)
                    .sendMessage(phone.id, PATH_CODEC_APPROVAL_DECISION, payload)
                    .await()
            } catch (t: Throwable) {
                Log.w(TAG, "Failed sending approval decision ($approvalId): ${t.message}")
                WearCodecStore.applyApprovalResult(
                    CodecApprovalResult(
                        approvalId = approvalId,
                        ok = false,
                        decision = decision.wireValue,
                        message = "Send failed",
                    ),
                )
            }
        }
    }

    fun ackRing(context: Context, ringId: String, dismiss: Boolean = false) {
        val appContext = context.applicationContext
        WearCodecStore.dismissRing(ringId, appContext)
        WearCodecRingNotifier.cancelRingNotification(appContext)
        if (!CodecRosterParser.isValidId(ringId)) return
        val payload = CodecApprovalParser.buildRingAckPayload(ringId, dismiss)
            .toByteArray(Charsets.UTF_8)
        scope.launch {
            val phone = WearSyncManager.refreshPhoneConnection(appContext) ?: return@launch
            try {
                Wearable.getMessageClient(appContext)
                    .sendMessage(phone.id, PATH_CODEC_RING_ACK, payload)
                    .await()
            } catch (t: Throwable) {
                Log.w(TAG, "Failed sending ring ack ($ringId): ${t.message}")
            }
        }
    }

    fun answerCallbackRing(context: Context, ring: CodecRingAlert) {
        val appContext = context.applicationContext
        WearCodecRingNotifier.cancelRingNotification(appContext)
        WearCodecStore.clearPersistedRing(appContext)
        if (!CodecRosterParser.isValidId(ring.id)) {
            WearCodecStore.dismissRing(ring.id, appContext)
            return
        }
        stopPlaybackAndCancelInternal(appContext, notifyPhone = false)
        continuousCallActive = WearCodecStore.state.value.inputMode == CodecInputMode.HANDS_FREE_VAD
        val turnId = "ring_${ring.id}"
        val caption = ring.replyText.ifEmpty { ring.message }
        WearCodecStore.beginAwaitingRingAudio(
            turnId = turnId,
            agentId = ring.agentId,
            caption = caption,
            passivePaused = false,
        )
        startTurnTimeout(turnId)
        val payload = CodecApprovalParser.buildRingAnswerPayload(ring).toByteArray(Charsets.UTF_8)
        scope.launch {
            val passivePaused = acquirePassiveGate()
            if (WearCodecStore.state.value.activeTurnId != turnId) {
                releasePassiveGate()
                return@launch
            }
            if (passivePaused) {
                WearCodecStore.beginAwaitingRingAudio(
                    turnId = turnId,
                    agentId = ring.agentId,
                    caption = caption,
                    passivePaused = true,
                )
            }
            val phone = WearSyncManager.refreshPhoneConnection(appContext)
            if (phone == null) {
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, "Phone not connected")
                return@launch
            }
            try {
                Wearable.getMessageClient(appContext)
                    .sendMessage(phone.id, PATH_CODEC_RING_ANSWER, payload)
                    .await()
            } catch (t: Throwable) {
                Log.w(TAG, "Failed sending callback ring answer (${ring.id}): ${t.message}")
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, "Could not reach phone")
            }
        }
    }

    fun onReplyChannelOpened(context: Context, channel: ChannelClient.Channel): Boolean {
        val chunkMeta = parseReplyChunkPath(channel.path)
        val singleMeta = if (chunkMeta == null) parseReplyAudioPath(channel.path) else null
        if (chunkMeta == null && singleMeta == null) return false

        val turnId = chunkMeta?.turnId ?: singleMeta!!.turnId
        val ext = chunkMeta?.ext ?: singleMeta!!.ext
        val appContext = context.applicationContext
        val dir = File(appContext.cacheDir, "codec_replies").apply { mkdirs() }
        val suffix = chunkMeta?.let { "c${it.chunkIndex}" } ?: "full"
        val partFile = File(dir, "${turnId}.${suffix}.${System.nanoTime()}.${ext}")
        val key = "${channel.nodeId}|${channel.path}"
        pendingReplies.put(key, PendingReplyReceive(turnId, chunkMeta, partFile))?.partFile?.delete()

        val channelClient = Wearable.getChannelClient(appContext)
        channelClient.receiveFile(channel, Uri.fromFile(partFile), false)
            .addOnFailureListener { e ->
                Log.w(TAG, "receiveFile failed for reply $turnId: ${e.message}")
                pendingReplies.remove(key)?.partFile?.delete()
                partFile.delete()
                channelClient.close(channel)
            }
        return true
    }

    fun onReplyInputClosed(context: Context, channel: ChannelClient.Channel, closeReason: Int): Boolean {
        val key = "${channel.nodeId}|${channel.path}"
        val pending = pendingReplies.remove(key) ?: return false
        val appContext = context.applicationContext
        Wearable.getChannelClient(appContext).close(channel)

        if (closeReason != ChannelClient.ChannelCallback.CLOSE_REASON_NORMAL ||
            !pending.partFile.isFile ||
            pending.partFile.length() <= 0L
        ) {
            pending.partFile.delete()
            if (pending.chunkMeta == null && WearCodecStore.state.value.activeTurnId == pending.turnId) {
                turnTimeoutJob?.cancel()
                releasePassiveGate()
                WearCodecStore.onPlaybackFinished(pending.turnId)
            }
            return true
        }

        val cMeta = pending.chunkMeta
        if (cMeta != null) {
            val activeTurn = WearCodecStore.state.value.activeTurnId
            val awaitingTurn = WearCodecStore.state.value.awaitingAudioTurnId
            if (activeTurn != cMeta.turnId && awaitingTurn != cMeta.turnId) {
                pending.partFile.delete()
                return true
            }
            when (val action = chunkQueue.enqueue(cMeta.turnId, cMeta.chunkIndex, cMeta.isFinal, pending.partFile)) {
                is ChunkQueueAction.PlayNow -> {
                    chunkWaitTimeoutJob?.cancel()
                    chunkWaitTimeoutJob = null
                    playReplyChunk(appContext, cMeta.turnId, action.file)
                }
                is ChunkQueueAction.Drop -> action.file.delete()
                else -> Unit
            }
            return true
        }

        playReplyAudio(appContext, pending.turnId, pending.partFile)
        return true
    }

    fun onReplyChannelClosed(channel: ChannelClient.Channel): Boolean {
        val key = "${channel.nodeId}|${channel.path}"
        val pending = pendingReplies.remove(key) ?: return false
        pending.partFile.delete()
        return true
    }

    private fun resetChunkQueue(newTurnId: String?) {
        chunkWaitTimeoutJob?.cancel()
        chunkWaitTimeoutJob = null
        chunkQueue.reset(newTurnId).forEach { it.delete() }
    }

    private fun startChunkWaitTimeout(context: Context, turnId: String) {
        chunkWaitTimeoutJob?.cancel()
        chunkWaitTimeoutJob = scope.launch {
            delay(CHUNK_WAIT_TIMEOUT_MS)
            if (WearCodecStore.state.value.activeTurnId == turnId) {
                Log.w(TAG, "Chunk wait timeout for turn=$turnId; finishing playback cleanly")
                resetChunkQueue(null)
                finishPlaybackAndRearm(context.applicationContext, turnId)
            }
        }
    }

    private fun playReplyChunk(context: Context, turnId: String, audioFile: File) {
        if (!WearCodecStore.onPlaybackStarted(turnId)) {
            audioFile.delete()
            resetChunkQueue(null)
            return
        }
        turnTimeoutJob?.cancel()
        turnTimeoutJob = null
        chunkWaitTimeoutJob?.cancel()
        chunkWaitTimeoutJob = null

        val player = activePlayer ?: CodecAudioPlayer(context.applicationContext).also { activePlayer = it }
        var lastLevel = 0.2f
        player.play(
            audioFile = audioFile,
            onAmplitude = { level -> lastLevel = level },
            onProgress = { progress -> WearCodecStore.updatePlaybackFrame(lastLevel, progress) },
            onCompleted = {
                when (val next = chunkQueue.onChunkCompleted(turnId)) {
                    is ChunkQueueAction.PlayNow -> {
                        playReplyChunk(context.applicationContext, turnId, next.file)
                    }
                    ChunkQueueAction.AllFinished -> {
                        finishPlaybackAndRearm(context.applicationContext, turnId)
                    }
                    ChunkQueueAction.WaitingForMore -> {
                        startChunkWaitTimeout(context.applicationContext, turnId)
                    }
                    else -> Unit
                }
            },
            onError = { err ->
                resetChunkQueue(null)
                continuousCallActive = false
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, err)
            },
        )
    }

    private fun playReplyAudio(context: Context, turnId: String, audioFile: File) {
        if (!WearCodecStore.onPlaybackStarted(turnId)) {
            audioFile.delete()
            return
        }
        turnTimeoutJob?.cancel()
        turnTimeoutJob = null

        val player = activePlayer ?: CodecAudioPlayer(context.applicationContext).also { activePlayer = it }
        var lastLevel = 0.2f
        player.play(
            audioFile = audioFile,
            onAmplitude = { level -> lastLevel = level },
            onProgress = { progress -> WearCodecStore.updatePlaybackFrame(lastLevel, progress) },
            onCompleted = {
                finishPlaybackAndRearm(context.applicationContext, turnId)
            },
            onError = { err ->
                continuousCallActive = false
                releasePassiveGate()
                WearCodecStore.onTurnError(turnId, err)
            },
        )
    }

    private fun finishPlaybackAndRearm(context: Context, turnId: String) {
        chunkWaitTimeoutJob?.cancel()
        chunkWaitTimeoutJob = null
        turnTimeoutJob?.cancel()
        turnTimeoutJob = null
        val snap = WearCodecStore.state.value
        val shouldRearm = codecScreenOpen &&
            continuousCallActive &&
            snap.inputMode == CodecInputMode.HANDS_FREE_VAD &&
            !snap.lastTurnDelegated &&
            snap.activeRing == null &&
            snap.activeApproval == null
        Log.i(
            TAG,
            "Playback completed turn=$turnId shouldRearm=$shouldRearm open=$codecScreenOpen call=$continuousCallActive mode=${snap.inputMode} delegated=${snap.lastTurnDelegated}",
        )
        WearCodecStore.onPlaybackFinished(turnId)
        if (shouldRearm) {
            rearmJob?.cancel()
            rearmJob = scope.launch {
                delay(AUTO_REARM_DELAY_MS)
                val cur = WearCodecStore.state.value
                if (codecScreenOpen &&
                    continuousCallActive &&
                    cur.turnState == CodecTurnState.IDLE &&
                    cur.activeRing == null &&
                    cur.activeApproval == null
                ) {
                    Log.i(TAG, "Auto-rearming mic for next continuous call turn")
                    startPushToTalk(context.applicationContext, fromAutoRearm = true)
                } else {
                    releasePassiveGate()
                }
            }
        } else {
            continuousCallActive = false
            releasePassiveGate()
        }
    }

    private fun acquirePassiveGate(): Boolean {
        if (passiveGateHeld.getAndSet(true)) {
            return WearCodecStore.state.value.passivePausedForCodec
        }
        return WearRecorderService.pauseForCodec()
    }

    private fun releasePassiveGate() {
        if (passiveGateHeld.getAndSet(false)) {
            WearRecorderService.resumeAfterCodec()
        }
        WearCodecStore.setPassivePaused(false)
    }
}
