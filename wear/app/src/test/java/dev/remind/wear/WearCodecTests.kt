package dev.remind.wear

import dev.remind.wear.audio.CodecPcmUtils
import dev.remind.wear.audio.CodecVadDecision
import dev.remind.wear.audio.CodecVadEndpointDetector
import dev.remind.wear.audio.PassiveRecordingGate
import dev.remind.wear.sync.ChunkQueueAction
import dev.remind.wear.sync.CodecAgent
import dev.remind.wear.sync.CodecApprovalParser
import dev.remind.wear.sync.CodecApprovalReducer
import dev.remind.wear.sync.CodecApprovalResult
import dev.remind.wear.sync.CodecAudioChunkQueue
import dev.remind.wear.sync.CodecCaptionPaginator
import dev.remind.wear.sync.CodecInputMode
import dev.remind.wear.sync.CodecRingAlert
import dev.remind.wear.sync.CodecRosterParser
import dev.remind.wear.sync.CodecTurnEvent
import dev.remind.wear.sync.CodecTurnReducer
import dev.remind.wear.sync.CodecTurnState
import dev.remind.wear.sync.CodecUiState
import dev.remind.wear.sync.WearCodecBridge
import dev.remind.wear.sync.WearPortraitCache
import dev.remind.wear.sync.WristApprovalDecision
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class WearCodecTests {
    @Test
    fun rosterParserSortsDefaultFirstRejectsBadIdsAndStepsCircularly() {
        val raw = """
            [
              {"id":"agent_beta","name":"Beta","displayName":"Beta Bot","adapter":"openai","isDefault":false,"hasAvatar":true,"avatarHash":"abc123"},
              {"id":"../evil","name":"Bad","adapter":"openai","isDefault":false},
              {"id":"agent_alpha","name":"Alpha","displayName":"Colonel","adapter":"remind_agent","isDefault":true,"hasAvatar":true,"nativeTts":true}
            ]
        """.trimIndent()

        val parsed = CodecRosterParser.parseAgentsJson(raw)
        assertEquals(2, parsed.size)
        assertEquals("agent_alpha", parsed[0].id)
        assertEquals("Colonel", parsed[0].label)
        assertEquals("agent_beta", parsed[1].id)
        assertEquals("Beta Bot", parsed[1].label)

        assertEquals(0, CodecRosterParser.resolveSelectedAgentIndex(parsed, null))
        assertEquals(1, CodecRosterParser.resolveSelectedAgentIndex(parsed, "agent_beta"))
        assertEquals(0, CodecRosterParser.resolveSelectedAgentIndex(parsed, "missing"))

        assertEquals(1, CodecRosterParser.stepAgentIndex(0, 1, 2))
        assertEquals(0, CodecRosterParser.stepAgentIndex(1, 1, 2))
        assertEquals(1, CodecRosterParser.stepAgentIndex(0, -1, 2))

        val roundTripped = CodecRosterParser.parseAgentsJson(CodecRosterParser.toAgentsJson(parsed))
        assertEquals(parsed, roundTripped)
        assertEquals("140.85", CodecRosterParser.frequencyForIndex(0))
        assertEquals("141.12", CodecRosterParser.frequencyForIndex(1))
    }

    @Test
    fun turnReducerDrivesLifecycleAndIgnoresStaleTurns() {
        val agent = CodecAgent(id = "agent_1", name = "Agent One", isDefault = true)
        var state = CodecUiState(
            agents = listOf(agent),
            selectedAgentId = agent.id,
            turnState = CodecTurnState.LISTENING,
            activeTurnId = "turn_1",
        )

        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(turnId = "turn_stale", agentId = agent.id, event = "error", error = "stale"),
        )
        assertEquals(CodecTurnState.LISTENING, state.turnState)

        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(turnId = "turn_1", agentId = agent.id, event = "connecting"),
        )
        assertEquals(CodecTurnState.CONNECTING, state.turnState)
        assertEquals(1, state.staticBurstNonce)

        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(turnId = "turn_1", agentId = agent.id, event = "transcript", transcript = "Check schedule"),
        )
        assertEquals(CodecTurnState.THINKING, state.turnState)
        assertEquals("Check schedule", state.transcript)

        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(turnId = "turn_1", agentId = agent.id, event = "status", statusText = "Checking calendar..."),
        )
        assertEquals("Checking calendar...", state.statusText)

        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(
                turnId = "turn_1",
                agentId = agent.id,
                event = "done",
                replyText = "You have a meeting at 3 PM.",
                hasAudio = true,
                ttsSource = "adapter_native",
            ),
        )
        assertEquals("turn_1", state.awaitingAudioTurnId)
        assertEquals("You have a meeting at 3 PM.", state.captionText)
        assertEquals("adapter_native", state.ttsSource)

        val textOnly = CodecTurnReducer.applyTurnEvent(
            state.copy(activeTurnId = "turn_2", awaitingAudioTurnId = null),
            CodecTurnEvent(
                turnId = "turn_2",
                agentId = agent.id,
                event = "done",
                replyText = "Text fallback reply",
                hasAudio = false,
                ttsError = "TTS offline",
            ),
        )
        assertEquals(CodecTurnState.IDLE, textOnly.turnState)
        assertNull(textOnly.activeTurnId)
        assertEquals("Text fallback reply", textOnly.captionText)

        val history = CodecTurnReducer.pushAmplitude(List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0f }, 1.5f)
        assertEquals(CodecUiState.AMPLITUDE_HISTORY_SIZE, history.size)
        assertEquals(1f, history.last(), 0.001f)

        // After cancelling/detaching (activeTurnId == null), stale in-flight BT packets must not resurrect the turn.
        val idle = state.copy(turnState = CodecTurnState.IDLE, activeTurnId = null, awaitingAudioTurnId = null)
        val afterStale = CodecTurnReducer.applyTurnEvent(
            idle,
            CodecTurnEvent(turnId = "turn_1", agentId = agent.id, event = "status", statusText = "Still thinking"),
        )
        assertEquals(CodecTurnState.IDLE, afterStale.turnState)
        assertNull(afterStale.activeTurnId)
    }

    @Test
    fun portraitCacheSavesHashesPrunesAndBlocksTraversal() {
        val dir = Files.createTempDirectory("remind-portrait-cache").toFile()
        try {
            val pngBytes = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3)
            assertFalse(WearPortraitCache.save(dir, "../escape", pngBytes, "h1"))
            assertTrue(WearPortraitCache.save(dir, "agent_a", pngBytes, "hash_a"))
            assertTrue(WearPortraitCache.save(dir, "agent_b", pngBytes, "hash_b"))
            assertArrayEquals(pngBytes, WearPortraitCache.readBytes(dir, "agent_a"))
            assertEquals("hash_a", WearPortraitCache.readHash(dir, "agent_a"))

            val pruned = WearPortraitCache.prune(dir, setOf("agent_a"))
            assertEquals(2, pruned) // .png + .sha256 for agent_b
            assertNotNull(WearPortraitCache.readBytes(dir, "agent_a"))
            assertNull(WearPortraitCache.readBytes(dir, "agent_b"))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun passiveRecordingGatePausesAndResumesPassiveCaptureCleanly() {
        val gate = PassiveRecordingGate()
        assertFalse(gate.acquire(timeoutMs = 100L))
        gate.release()

        val passiveRunning = AtomicBoolean(true)
        val pausedConfirmed = CountDownLatch(1)
        val resumedConfirmed = CountDownLatch(1)
        val interrupted = AtomicBoolean(false)

        gate.markPassiveMicAcquired()
        val passiveThread = Thread {
            while (passiveRunning.get()) {
                if (gate.isGated) {
                    gate.markPassiveMicReleased()
                    pausedConfirmed.countDown()
                    gate.awaitWhileGated { passiveRunning.get() }
                    if (passiveRunning.get()) {
                        gate.markPassiveMicAcquired()
                        resumedConfirmed.countDown()
                    }
                    break
                }
                Thread.sleep(10L)
            }
        }
        passiveThread.start()

        val wasPaused = gate.acquire(timeoutMs = 1_000L) { interrupted.set(true) }
        assertTrue(wasPaused)
        assertTrue(interrupted.get())
        assertTrue(pausedConfirmed.await(1, TimeUnit.SECONDS))
        assertFalse(gate.isMicHeldByPassive)

        gate.release()
        assertTrue(resumedConfirmed.await(1, TimeUnit.SECONDS))
        assertTrue(gate.isMicHeldByPassive)
        passiveRunning.set(false)
        passiveThread.join(1_000L)
    }

    @Test
    fun pcmUtilsComputesRmsAndWritesValidWavHeader() {
        val silence = ByteArray(640)
        assertEquals(0f, CodecPcmUtils.computeRmsAmplitude(silence), 0.0001f)

        val loud = ByteArray(640)
        val bb = ByteBuffer.wrap(loud).order(ByteOrder.LITTLE_ENDIAN)
        for (i in 0 until 320) {
            bb.putShort(if (i % 2 == 0) 12000 else -12000)
        }
        assertTrue(CodecPcmUtils.computeRmsAmplitude(loud) > 0.5f)

        val dir = Files.createTempDirectory("remind-wav-test").toFile()
        try {
            val pcm = File(dir, "clip.pcm").apply { writeBytes(loud) }
            val wav = File(dir, "clip.wav")
            assertTrue(CodecPcmUtils.writeWavFromPcm(pcm, wav, sampleRate = 16_000, channels = 1))
            val bytes = wav.readBytes()
            assertEquals(44 + loud.size, bytes.size)
            assertEquals("RIFF", String(bytes, 0, 4, Charsets.US_ASCII))
            assertEquals("WAVE", String(bytes, 8, 4, Charsets.US_ASCII))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun replyAndTurnChannelPathParsingValidatesSegments() {
        val ok = WearCodecBridge.parseReplyAudioPath("/remind/codec/reply-audio/turn_123/mp3")
        assertNotNull(ok)
        assertEquals("turn_123", ok?.turnId)
        assertEquals("mp3", ok?.ext)

        assertNull(WearCodecBridge.parseReplyAudioPath("/remind/codec/reply-audio/../mp3"))
        assertNull(WearCodecBridge.parseReplyAudioPath("/remind/codec/reply-audio/turn_123/exe"))
        assertEquals(
            "/remind/codec/turn-audio/turn_1/agent_1/ogg",
            WearCodecBridge.buildTurnAudioPath("turn_1", "agent_1", "ogg"),
        )
    }

    @Test
    fun wristApprovalDecisionRestrictsToAllowOnceOrDenyNeverAlways() {
        val values = WristApprovalDecision.entries.map { it.wireValue }
        assertEquals(listOf("allow_once", "deny"), values)
        assertFalse(values.any { it.contains("always", ignoreCase = true) })

        val allowPayload = JSONObject(CodecApprovalParser.buildDecisionPayload("appr_1", WristApprovalDecision.ALLOW_ONCE))
        assertEquals("appr_1", allowPayload.getString("approvalId"))
        assertEquals("allow_once", allowPayload.getString("decision"))
        assertEquals("watch", allowPayload.getString("decidedVia"))

        val denyPayload = JSONObject(CodecApprovalParser.buildDecisionPayload("appr_2", WristApprovalDecision.DENY))
        assertEquals("deny", denyPayload.getString("decision"))
    }

    @Test
    fun approvalParserAndReducerHandleIncomingRingAndLifecycle() {
        val approvalsRaw = """
            [
              {"id":"../bad","title":"Ignore"},
              {
                "id":"appr_101",
                "kind":"mcp_mutation",
                "agentId":"agent_a",
                "agentName":"Triage Bot",
                "title":"Delete memory",
                "summary":"delete_memory(memory_id: m-9)",
                "actionType":"delete_memory",
                "scope":"memories.delete",
                "arguments":{"memory_id":"m-9","dry_run":false}
              }
            ]
        """.trimIndent()
        val parsed = CodecApprovalParser.parseApprovalsJson(approvalsRaw)
        assertEquals(1, parsed.size)
        assertEquals("appr_101", parsed[0].id)
        assertEquals("memories.delete", parsed[0].scope)
        assertEquals("memory_id=m-9", parsed[0].argumentsSummary)

        val ringRaw = """
            {
              "id":"ring_55",
              "agentId":"agent_b",
              "agentName":"Colonel",
              "reason":"approval_pending",
              "title":"Delete memory",
              "message":"Confirm deleting memory m-9",
              "approvalId":"appr_101",
              "priority":"urgent"
            }
        """.trimIndent()
        val ring = CodecApprovalParser.parseRingJson(ringRaw)
        assertNotNull(ring)
        assertEquals("ring_55", ring?.id)
        assertEquals("appr_101", ring?.approvalId)

        var state = CodecUiState(
            agents = listOf(
                CodecAgent(id = "agent_a", name = "Alpha", isDefault = true),
                CodecAgent(id = "agent_b", name = "Colonel", isDefault = false),
            ),
            selectedAgentId = "agent_a",
        )
        state = CodecApprovalReducer.applyPendingApprovals(state, parsed)
        state = CodecApprovalReducer.applyIncomingRing(state, ring!!)
        assertEquals("agent_b", state.selectedAgentId)
        assertEquals("appr_101", state.activeApproval?.id)
        assertEquals(1, state.staticBurstNonce)

        state = CodecApprovalReducer.markApprovalSubmitting(state, "appr_101")
        assertTrue(state.activeApproval?.submitting == true)

        state = CodecApprovalReducer.applyApprovalResult(
            state,
            CodecApprovalResult(approvalId = "appr_101", ok = true, decision = "allow_once", status = "approved"),
        )
        assertTrue(state.pendingApprovals.isEmpty())
        assertNull(state.activeRing)
        assertEquals("Allowed once", state.approvalStatusMessage)
    }

    @Test
    fun switchingAgentIsolatesCaptionAndClearsStaleReply() {
        val gaia = CodecAgent(id = "gaia", name = "Gaia", isDefault = true)
        val freya = CodecAgent(id = "freya", name = "Freya", isDefault = false)
        var state = CodecUiState(
            agents = listOf(gaia, freya),
            selectedAgentId = gaia.id,
            turnState = CodecTurnState.THINKING,
            activeTurnId = "t1",
        )
        state = CodecTurnReducer.applyTurnEvent(
            state,
            CodecTurnEvent(
                turnId = "t1",
                agentId = gaia.id,
                event = "done",
                transcript = "Hey Gaia",
                replyText = "Gaia reply only",
                hasAudio = false,
            ),
        )
        assertEquals("Gaia reply only", state.captionText)

        // Switching to Freya must not keep Gaia's reply or transcript on screen.
        state = CodecTurnReducer.selectAgent(state, freya.id)
        assertEquals(freya.id, state.selectedAgentId)
        assertEquals("", state.captionText)
        assertEquals("", state.transcript)
        assertEquals("", state.statusText)

        // Switching back to Gaia restores Gaia's own last caption.
        state = CodecTurnReducer.selectAgent(state, gaia.id)
        assertEquals(gaia.id, state.selectedAgentId)
        assertEquals("Gaia reply only", state.captionText)
    }

    @Test
    fun vadEndpointDetectorAutoStopsAfterTrailingSilence() {
        val vad = CodecVadEndpointDetector(
            minSpeechMs = 180L,
            trailingSilenceMs = 1_200L,
            noSpeechTimeoutMs = 6_000L,
            minTotalDurationMs = 600L,
        )
        var t = 0L
        // 300ms ambient quiet room before speech
        repeat(6) {
            t += 50L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.02f, t))
        }
        assertFalse(vad.hasDetectedSpeech)

        // 500ms of clear speech
        repeat(10) {
            t += 50L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.28f, t))
        }
        assertTrue(vad.hasDetectedSpeech)

        // 1150ms of trailing silence should still continue
        repeat(23) {
            t += 50L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.02f, t))
        }
        // Reaching 1200ms trailing silence triggers AUTO_SEND
        t += 50L
        assertEquals(CodecVadDecision.AUTO_SEND, vad.onFrame(0.02f, t))
    }

    @Test
    fun vadEndpointDetectorIgnoresStartupPopAndCapsNoiseFloor() {
        val vad = CodecVadEndpointDetector(
            minSpeechMs = 180L,
            trailingSilenceMs = 1_200L,
            noSpeechTimeoutMs = 10_000L,
            minTotalDurationMs = 600L,
            warmupIgnoreMs = 150L,
        )
        // Loud startup ADC pop / haptic transient during first 100ms must not trigger speech or poison noise floor.
        assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.95f, 40L))
        assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.85f, 100L))
        assertFalse(vad.hasDetectedSpeech)
        assertTrue(vad.currentNoiseFloor <= 0.03f)

        // Quiet ambient noise, then normal speech at 0.24 amplitude should trigger cleanly.
        var t = 150L
        repeat(6) {
            t += 50L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.03f, t))
        }
        repeat(6) {
            t += 50L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.24f, t))
        }
        assertTrue(vad.hasDetectedSpeech)
    }

    @Test
    fun vadEndpointDetectorUsesSileroProbabilityForQuietSpeechAndIgnoresLoudNoise() {
        val vad = CodecVadEndpointDetector(
            minSpeechMs = 160L,
            trailingSilenceMs = 1_200L,
            noSpeechTimeoutMs = 12_000L,
            minTotalDurationMs = 600L,
            warmupIgnoreMs = 150L,
        )
        // Loud non-speech impulse after warmup (high RMS, low Silero prob) must not trigger speech.
        var t = 160L
        repeat(8) {
            t += 40L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.85f, t, speechProb = 0.04f))
        }
        assertFalse(vad.hasDetectedSpeech)

        // Quiet wrist-distance speech (low RMS 0.035, high Silero prob 0.72) must trigger cleanly.
        repeat(6) {
            t += 40L
            assertEquals(CodecVadDecision.CONTINUE, vad.onFrame(0.035f, t, speechProb = 0.72f))
        }
        assertTrue(vad.hasDetectedSpeech)

        // 1.2s of silence after speech must auto-send.
        var decision = CodecVadDecision.CONTINUE
        repeat(35) {
            t += 40L
            decision = vad.onFrame(0.01f, t, speechProb = 0.02f)
            if (decision == CodecVadDecision.AUTO_SEND) return@repeat
        }
        assertEquals(CodecVadDecision.AUTO_SEND, decision)
    }

    @Test
    fun vadEndpointDetectorTimesOutOnPureSilenceAndAdaptsNoiseFloor() {
        val vad = CodecVadEndpointDetector(noSpeechTimeoutMs = 6_000L)
        var decision = CodecVadDecision.CONTINUE
        var t = 0L
        // Moderate constant ambient noise (0.07) below onset floor should not falsely trigger speech
        while (t < 6_000L) {
            t += 100L
            decision = vad.onFrame(0.07f, t)
        }
        assertFalse(vad.hasDetectedSpeech)
        assertEquals(CodecVadDecision.NO_SPEECH_TIMEOUT, decision)
    }

    @Test
    fun inputModeWireRoundTripAndToggle() {
        assertEquals(CodecInputMode.HANDS_FREE_VAD, CodecInputMode.fromWire(null))
        assertEquals(CodecInputMode.HANDS_FREE_VAD, CodecInputMode.fromWire("vad"))
        assertEquals(CodecInputMode.WALKIE_TALKIE, CodecInputMode.fromWire("ptt"))
        assertEquals(CodecInputMode.WALKIE_TALKIE, CodecInputMode.HANDS_FREE_VAD.toggled())
        assertEquals(CodecInputMode.HANDS_FREE_VAD, CodecInputMode.WALKIE_TALKIE.toggled())
    }

    @Test
    fun callbackReadyRingParsesAudioFieldsAndAnswerPayload() {
        val raw = """
            {
              "id":"ring_cb_1",
              "agentId":"agent_gaia",
              "agentName":"Gaia",
              "reason":"callback_ready",
              "title":"Gaia is ready",
              "message":"Found two meetings tomorrow.",
              "audioUrl":"/v1/external-agents/agent_gaia/voice-audio/abc",
              "audioContentType":"audio/mpeg",
              "chatSessionId":"sess_1",
              "messageId":"msg_1",
              "replyText":"You have two meetings tomorrow at 9 AM and 2 PM."
            }
        """.trimIndent()

        val ring = CodecApprovalParser.parseRingJson(raw)
        assertNotNull(ring)
        assertTrue(ring!!.isCallbackReady)
        assertEquals("/v1/external-agents/agent_gaia/voice-audio/abc", ring.audioUrl)
        assertEquals("audio/mpeg", ring.audioContentType)
        assertEquals("sess_1", ring.chatSessionId)
        assertEquals("msg_1", ring.messageId)
        assertEquals("You have two meetings tomorrow at 9 AM and 2 PM.", ring.replyText)

        val answerPayload = JSONObject(CodecApprovalParser.buildRingAnswerPayload(ring))
        assertEquals("ring_cb_1", answerPayload.getString("ringId"))
        assertEquals("agent_gaia", answerPayload.getString("agentId"))
        assertEquals("/v1/external-agents/agent_gaia/voice-audio/abc", answerPayload.getString("audioUrl"))

        val detachPayload = JSONObject(CodecApprovalParser.buildTurnDetachPayload("turn_9", "agent_gaia"))
        assertEquals("turn_9", detachPayload.getString("turnId"))
        assertEquals("agent_gaia", detachPayload.getString("agentId"))
    }

    @Test
    fun delegatedTurnEventSetsBackgroundStatusWhenNoAudio() {
        val agent = CodecAgent(id = "agent_gaia", name = "Gaia", isDefault = true)
        val initial = CodecUiState(
            agents = listOf(agent),
            selectedAgentId = agent.id,
            turnState = CodecTurnState.THINKING,
            activeTurnId = "turn_bg",
        )
        val next = CodecTurnReducer.applyTurnEvent(
            initial,
            CodecTurnEvent(
                turnId = "turn_bg",
                agentId = agent.id,
                event = "done",
                replyText = "Still checking — I'll ring you.",
                hasAudio = false,
                delegated = true,
                jobId = "job_123",
            ),
        )
        assertEquals(CodecTurnState.IDLE, next.turnState)
        assertEquals("Working in background", next.statusText)
        assertEquals("Still checking — I'll ring you.", next.captionText)
    }

    @Test
    fun parseTurnEventAndReducerIgnoreJsonNullStatus() {
        val parsed = CodecRosterParser.parseTurnEvent(
            """{"turnId":"t1","agentId":"a1","event":"status","statusText":null,"replyText":null}""",
        )
        assertNotNull(parsed)
        assertEquals("", parsed!!.statusText)
        assertEquals("", parsed.replyText)

        val initial = CodecUiState(
            turnState = CodecTurnState.THINKING,
            activeTurnId = "t1",
            statusText = "Thinking...",
        )
        val afterLiteralNull = CodecTurnReducer.applyTurnEvent(
            initial,
            CodecTurnEvent(turnId = "t1", agentId = "a1", event = "status", statusText = "null"),
        )
        assertEquals("Thinking...", afterLiteralNull.statusText)
    }

    @Test
    fun captionPaginatorTracksSpokenProgressAcrossWordBoundedPages() {
        val reply =
            "You have two meetings tomorrow morning, one with Alex at nine thirty and another design review right after lunch."
        val pages = CodecCaptionPaginator.paginate(reply, maxCharsPerPage = 42)
        assertTrue(pages.size >= 3)
        for (page in pages) {
            assertTrue(page.length <= 42)
        }
        assertEquals(pages.first(), CodecCaptionPaginator.pageForProgress(reply, 0.0f, maxCharsPerPage = 42))
        assertEquals(pages.last(), CodecCaptionPaginator.pageForProgress(reply, 0.99f, maxCharsPerPage = 42))
        val mid = CodecCaptionPaginator.pageForProgress(reply, 0.5f, maxCharsPerPage = 42)
        assertTrue(mid in pages)
        assertTrue(mid != pages.first() || pages.size == 1)
    }

    @Test
    fun ringJsonRoundTripsLosslesslyForIntentAndRestartPersistence() {
        val original = CodecRingAlert(
            id = "edac80d6-1104-4718-98b3-af80811c7416",
            agentId = "50f18773-2bcc-4688-9ed6-77bbf0d7cefb",
            agentName = "Gaia",
            reason = "callback_ready",
            title = "Gaia is ready",
            message = "Finished checking your list.",
            audioUrl = "/v1/external-agents/50f18773-2bcc-4688-9ed6-77bbf0d7cefb/voice-audio/abc123",
            audioContentType = "audio/mpeg",
            chatSessionId = "sess_9",
            messageId = "msg_9",
            replyText = "Finished checking your list.",
            priority = "normal",
            createdAtMs = 1_798_788_488_000L,
        )
        val encoded = CodecApprovalParser.toRingJson(original)
        val decoded = CodecApprovalParser.parseRingJson(encoded)
        assertEquals(original, decoded)
    }

    @Test
    fun parseRingJsonIgnoresLiteralNullApprovalIdSoPendingApprovalSyncDoesNotClearRing() {
        val raw = """{
            "id":"edac80d6-1104-4718-98b3-af80811c7416",
            "agentId":"agent_gaia",
            "agentName":"Gaia",
            "reason":"callback_ready",
            "title":"Gaia is ready",
            "message":"Done.",
            "approvalId":"null",
            "audioUrl":"/v1/external-agents/agent_gaia/voice-audio/abc",
            "audioContentType":"audio/mpeg",
            "chatSessionId":"null",
            "messageId":"null",
            "replyText":"Done."
        }"""
        val ring = CodecApprovalParser.parseRingJson(raw)
        assertNotNull(ring)
        assertNull(ring!!.approvalId)
        assertEquals("", ring.chatSessionId)
        assertEquals("", ring.messageId)

        val ringingState = CodecApprovalReducer.applyIncomingRing(CodecUiState(), ring)
        val afterEmptyApprovals = CodecApprovalReducer.applyPendingApprovals(ringingState, emptyList())
        assertEquals(ring.id, afterEmptyApprovals.activeRing?.id)
    }

    @Test
    fun replyChunkPathParsingValidatesAllSegments() {
        val c0 = WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/turn_abc/0/0/mp3")
        assertNotNull(c0)
        assertEquals("turn_abc", c0!!.turnId)
        assertEquals(0, c0.chunkIndex)
        assertFalse(c0.isFinal)
        assertEquals("mp3", c0.ext)

        val cFinal = WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/turn_abc/2/1/wav")
        assertNotNull(cFinal)
        assertEquals(2, cFinal!!.chunkIndex)
        assertTrue(cFinal.isFinal)
        assertEquals("wav", cFinal.ext)

        assertNull(WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/../0/0/mp3"))
        assertNull(WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/turn_abc/-1/0/mp3"))
        assertNull(WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/turn_abc/0/maybe/mp3"))
        assertNull(WearCodecBridge.parseReplyChunkPath("/remind/codec/reply-chunk/turn_abc/0/1/exe"))
    }

    @Test
    fun audioChunkQueueOrdersOutOfOrderChunksAndCompletesCleanly() {
        val dir = Files.createTempDirectory("remind-chunk-queue").toFile()
        try {
            val f0 = File(dir, "c0.mp3").apply { writeBytes(byteArrayOf(1, 2)) }
            val f1 = File(dir, "c1.mp3").apply { writeBytes(byteArrayOf(3, 4)) }
            val f2 = File(dir, "c2.mp3").apply { writeBytes(byteArrayOf(5, 6)) }
            val stale = File(dir, "stale.mp3").apply { writeBytes(byteArrayOf(9)) }

            val queue = CodecAudioChunkQueue()
            queue.reset("turn_1")

            // Chunk 1 arriving before chunk 0 buffers instead of playing out of order.
            assertEquals(ChunkQueueAction.Queued, queue.enqueue("turn_1", 1, false, f1))
            // Chunk from another turn is dropped.
            assertTrue(queue.enqueue("turn_other", 0, true, stale) is ChunkQueueAction.Drop)

            // Chunk 0 arrives -> starts playing immediately.
            val play0 = queue.enqueue("turn_1", 0, false, f0)
            assertEquals(ChunkQueueAction.PlayNow(f0), play0)

            // Chunk 0 finishes -> plays buffered chunk 1 immediately.
            val play1 = queue.onChunkCompleted("turn_1")
            assertEquals(ChunkQueueAction.PlayNow(f1), play1)

            // Chunk 1 finishes before chunk 2 arrives -> waits for more.
            assertEquals(ChunkQueueAction.WaitingForMore, queue.onChunkCompleted("turn_1"))

            // Chunk 2 arrives marked final -> plays immediately.
            val play2 = queue.enqueue("turn_1", 2, true, f2)
            assertEquals(ChunkQueueAction.PlayNow(f2), play2)

            // Chunk 2 finishes -> AllFinished!
            assertEquals(ChunkQueueAction.AllFinished, queue.onChunkCompleted("turn_1"))

            // Also verify onTurnDone closes cleanly if last chunk had isFinal=false.
            val fOnly = File(dir, "only.mp3").apply { writeBytes(byteArrayOf(7)) }
            queue.reset("turn_2")
            assertEquals(ChunkQueueAction.PlayNow(fOnly), queue.enqueue("turn_2", 0, false, fOnly))
            assertEquals(ChunkQueueAction.WaitingForMore, queue.onChunkCompleted("turn_2"))
            assertEquals(ChunkQueueAction.AllFinished, queue.onTurnDone("turn_2", totalChunks = 1))
        } finally {
            dir.deleteRecursively()
        }
    }
}
