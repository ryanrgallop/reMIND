package com.friend.ios.wear

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.net.Uri
import android.os.Build
import android.util.Base64
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.google.android.gms.tasks.Tasks
import com.google.android.gms.wearable.Asset
import com.google.android.gms.wearable.ChannelClient
import com.google.android.gms.wearable.PutDataMapRequest
import com.google.android.gms.wearable.Wearable
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStreamReader
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

object WearCodecBridge {
    private const val TAG = "RemindWearCodecBridge"
    private const val PREFS_AVATAR_HASHES = "remind_wear_codec_avatar_hashes"
    private const val PREFS_SEEN_RINGS = "remind_wear_codec_seen_rings"
    private const val CALLBACK_CHANNEL_ID = "remind_agent_callbacks"
    private const val INCOMING_CALL_CHANNEL_ID = "remind_agent_incoming_call_v2"
    private const val INCOMING_CALL_TIMEOUT_MS = 25_000L
    private val INCOMING_CALL_VIBRATION_MS = longArrayOf(0L, 280L, 180L, 280L, 420L, 280L)
    const val EXTRA_INCOMING_RING_JSON = "com.friend.ios.wear.EXTRA_INCOMING_RING_JSON"
    const val EXTRA_INCOMING_RING_ID = "com.friend.ios.wear.EXTRA_INCOMING_RING_ID"
    const val EXTRA_LOCKSCREEN_CALL = "com.friend.ios.wear.EXTRA_LOCKSCREEN_CALL"
    private const val CALLBACK_POLL_INTERVAL_SECONDS = 4L
    private const val CALLBACK_POLL_MAX_TICKS = 45
    private const val MAX_AVATAR_BYTES = 512 * 1024
    private const val MAX_RING_META_CACHE = 64
    private const val MAX_CANCELLED_TURNS = 64
    private const val MAX_SEEN_RINGS = 128
    private const val SEEN_RING_TTL_MS = 24L * 60L * 60L * 1000L
    private const val DELTA_THROTTLE_MS = 350L
    private const val INBOX_SYNC_THROTTLE_MS = 15_000L
    private const val BUILTIN_REMIND_AGENT_ID = "builtin-remind"

    private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
    private val VALID_ID_REGEX = Regex("""^[a-zA-Z0-9_-]{1,80}$""")
    private val VOICE_AUDIO_PATH_REGEX = Regex("""^/v1/external-agents/[a-zA-Z0-9_-]{1,80}/voice-audio/[a-zA-Z0-9_-]{1,80}$""")
    private val syncExecutor = Executors.newSingleThreadExecutor()
    private val turnExecutor = Executors.newCachedThreadPool()
    private val replyChunkExecutor = Executors.newSingleThreadExecutor()
    private val callbackPollScheduler = Executors.newSingleThreadScheduledExecutor()

    @Volatile
    private var lastInboxSyncMs = 0L

    private val pendingTurnReceives = ConcurrentHashMap<String, PendingTurnReceive>()
    private val activeCalls = ConcurrentHashMap<String, Call>()
    private val cancelledTurnsLock = Any()
    private val cancelledTurnsMap = object : LinkedHashMap<String, Boolean>(MAX_CANCELLED_TURNS, 0.75f, false) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Boolean>?): Boolean =
            size > MAX_CANCELLED_TURNS
    }
    private val activeCallbackPolls = ConcurrentHashMap<String, ScheduledFuture<*>>()
    private val ringMetaLock = Any()
    private val ringMetaCache = object : LinkedHashMap<String, RingCallbackMeta>(MAX_RING_META_CACHE, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, RingCallbackMeta>?): Boolean =
            size > MAX_RING_META_CACHE
    }

    private fun markTurnCancelled(turnId: String) {
        synchronized(cancelledTurnsLock) {
            cancelledTurnsMap[turnId] = true
        }
    }

    private fun isTurnCancelled(turnId: String): Boolean = synchronized(cancelledTurnsLock) {
        cancelledTurnsMap.containsKey(turnId)
    }

    private fun consumeTurnCancelled(turnId: String): Boolean = synchronized(cancelledTurnsLock) {
        cancelledTurnsMap.remove(turnId) != null
    }

    private fun putRingMeta(ringId: String, meta: RingCallbackMeta) {
        synchronized(ringMetaLock) {
            ringMetaCache[ringId] = meta
        }
    }

    private fun getRingMeta(ringId: String): RingCallbackMeta? = synchronized(ringMetaLock) {
        ringMetaCache[ringId]
    }

    private fun isRingSeen(prefs: android.content.SharedPreferences, ringId: String, nowMs: Long): Boolean {
        val raw = prefs.all[ringId] ?: return false
        return when (raw) {
            is Long -> (nowMs - raw) < SEEN_RING_TTL_MS
            is Boolean -> raw
            else -> false
        }
    }

    private fun markRingSeen(prefs: android.content.SharedPreferences, ringId: String, nowMs: Long) {
        val editor = prefs.edit().putLong(ringId, nowMs)
        val entries = prefs.all.entries
        if (entries.size > MAX_SEEN_RINGS) {
            val expiredOrOld = entries
                .map { (k, v) -> k to (v as? Long ?: 0L) }
                .sortedBy { it.second }
            for ((k, ts) in expiredOrOld) {
                if (k == ringId) continue
                if ((nowMs - ts) >= SEEN_RING_TTL_MS || entries.size > MAX_SEEN_RINGS) {
                    editor.remove(k)
                }
            }
        }
        editor.apply()
    }

    private data class RingCallbackMeta(
        val agentId: String,
        val agentName: String,
        val audioUrl: String,
        val audioContentType: String,
        val replyText: String,
    )

    data class TurnAudioMeta(
        val turnId: String,
        val agentId: String,
        val ext: String,
    )

    private data class PendingTurnReceive(
        val nodeId: String,
        val meta: TurnAudioMeta,
        val partFile: File,
    )

    fun parseTurnAudioPath(path: String): TurnAudioMeta? {
        if (!path.startsWith(WearBridgeStore.PATH_CODEC_TURN_AUDIO_PREFIX)) return null
        val tail = path.removePrefix(WearBridgeStore.PATH_CODEC_TURN_AUDIO_PREFIX)
        val parts = tail.split('/')
        if (parts.size != 3) return null
        val turnId = parts[0].trim()
        val agentId = parts[1].trim()
        val ext = parts[2].trim().lowercase()
        if (!VALID_ID_REGEX.matches(turnId) || !VALID_ID_REGEX.matches(agentId)) return null
        if (ext != "ogg" && ext != "wav") return null
        return TurnAudioMeta(turnId = turnId, agentId = agentId, ext = ext)
    }

    fun enqueueAgentSync(context: Context) {
        val appContext = context.applicationContext
        syncExecutor.execute {
            try {
                syncAgentsToWatch(appContext)
            } catch (t: Throwable) {
                Log.w(TAG, "Codec agent sync failed: ${t.message}")
            }
        }
    }

    fun onChannelOpened(context: Context, channel: ChannelClient.Channel): Boolean {
        val meta = parseTurnAudioPath(channel.path) ?: return false
        val appContext = context.applicationContext
        val channelClient = Wearable.getChannelClient(appContext)
        val partFile = File(
            WearBridgeStore.stagingDir(appContext),
            "codec_${meta.turnId}_${System.nanoTime()}.${meta.ext}",
        )
        val key = "${channel.nodeId}|${channel.path}"
        pendingTurnReceives.put(key, PendingTurnReceive(channel.nodeId, meta, partFile))?.partFile?.delete()

        channelClient.receiveFile(channel, Uri.fromFile(partFile), false)
            .addOnFailureListener { e ->
                Log.e(TAG, "Codec turn receiveFile failed (${meta.turnId}): ${e.message}")
                pendingTurnReceives.remove(key)?.partFile?.delete()
                partFile.delete()
                channelClient.close(channel)
                sendTurnEvent(
                    appContext,
                    channel.nodeId,
                    turnId = meta.turnId,
                    agentId = meta.agentId,
                    event = "error",
                    error = "Audio transfer failed",
                )
            }
        return true
    }

    fun onInputClosed(context: Context, channel: ChannelClient.Channel, closeReason: Int): Boolean {
        val key = "${channel.nodeId}|${channel.path}"
        val pending = pendingTurnReceives.remove(key) ?: return false
        val appContext = context.applicationContext
        Wearable.getChannelClient(appContext).close(channel)

        if (closeReason != ChannelClient.ChannelCallback.CLOSE_REASON_NORMAL ||
            !pending.partFile.isFile ||
            pending.partFile.length() <= 0L
        ) {
            pending.partFile.delete()
            sendTurnEvent(
                appContext,
                pending.nodeId,
                turnId = pending.meta.turnId,
                agentId = pending.meta.agentId,
                event = "error",
                error = "Voice clip transfer interrupted",
            )
            return true
        }

        turnExecutor.execute {
            processVoiceTurn(appContext, pending.nodeId, pending.meta, pending.partFile)
        }
        return true
    }

    fun onChannelClosed(channel: ChannelClient.Channel): Boolean {
        val key = "${channel.nodeId}|${channel.path}"
        val pending = pendingTurnReceives.remove(key) ?: return false
        pending.partFile.delete()
        return true
    }

    fun cancelTurnFromJson(rawJson: String) {
        val turnId = try {
            JSONObject(rawJson).optString("turnId", "").trim()
        } catch (_: Throwable) {
            ""
        }
        if (turnId.isEmpty()) return
        markTurnCancelled(turnId)
        activeCalls.remove(turnId)?.cancel()
    }

    fun detachTurnFromJson(context: Context, rawJson: String) {
        val parsed = try {
            JSONObject(rawJson)
        } catch (_: Throwable) {
            return
        }
        val turnId = parsed.optString("turnId", "").trim()
        val agentId = parsed.optString("agentId", "").trim()
        if (turnId.isNotEmpty()) {
            // Closing the HTTP stream triggers the backend's clean background-job handoff.
            markTurnCancelled(turnId)
            activeCalls.remove(turnId)?.cancel()
        }
        if (agentId.isNotEmpty()) {
            startCallbackPolling(context.applicationContext, agentId)
        }
    }

    fun handleWatchWarm(context: Context, rawJson: String) {
        val agentId = try {
            JSONObject(rawJson).optString("agentId", "").trim()
        } catch (_: Throwable) {
            ""
        }
        if (!VALID_ID_REGEX.matches(agentId)) return
        val appContext = context.applicationContext
        turnExecutor.execute {
            try {
                executePostJson(appContext, "v1/external-agents/$agentId/warm", "{}")
            } catch (_: Throwable) {
            }
        }
    }

    private fun startCallbackPolling(context: Context, agentId: String) {
        val key = agentId.ifBlank { "_any" }
        activeCallbackPolls.remove(key)?.cancel(false)
        val ticks = AtomicInteger(0)
        val appContext = context.applicationContext
        val future = callbackPollScheduler.scheduleAtFixedRate(
            {
                if (ticks.incrementAndGet() > CALLBACK_POLL_MAX_TICKS) {
                    activeCallbackPolls.remove(key)?.cancel(false)
                    return@scheduleAtFixedRate
                }
                enqueueWatchInboxSync(appContext, throttled = false)
            },
            CALLBACK_POLL_INTERVAL_SECONDS,
            CALLBACK_POLL_INTERVAL_SECONDS,
            TimeUnit.SECONDS,
        )
        activeCallbackPolls[key] = future
    }

    private fun stopCallbackPolling(agentId: String) {
        if (agentId.isNotBlank()) {
            activeCallbackPolls.remove(agentId)?.cancel(false)
        }
        activeCallbackPolls.remove("_any")?.cancel(false)
    }

    private fun syncAgentsToWatch(context: Context) {
        val responseBody = executeGetString(context, "v1/external-agents") ?: return
        val agentsArray = try {
            JSONArray(responseBody)
        } catch (t: Throwable) {
            Log.w(TAG, "Invalid /v1/external-agents JSON: ${t.message}")
            return
        }

        val hashPrefs = context.getSharedPreferences(PREFS_AVATAR_HASHES, Context.MODE_PRIVATE)
        val previousAgentIds = hashPrefs.all.keys.toSet()
        val activeAgentIds = mutableSetOf<String>()
        val watchRoster = JSONArray()
        val dataClient = Wearable.getDataClient(context)
        val nowMs = System.currentTimeMillis()

        var hasExplicitDefault = false
        for (i in 0 until agentsArray.length()) {
            val obj = agentsArray.optJSONObject(i) ?: continue
            val id = obj.optString("id", "").trim()
            if (!VALID_ID_REGEX.matches(id) || id == BUILTIN_REMIND_AGENT_ID) continue
            activeAgentIds += id
            if (obj.optBoolean("is_default", false)) {
                hasExplicitDefault = true
            }

            val discovered = obj.optJSONObject("discovered")
            val caps = discovered?.optJSONObject("capabilities")
            val name = obj.optString("name", "").trim()
            val displayName = discovered?.optString("display_name", "").orEmpty().trim()
            val effectiveAvatar = obj.optString("effective_avatar_url", "").trim()
            val avatarPath = obj.optString("avatar_thumbnail_path", "").trim()
            val effectiveVoice = obj.optString("effective_voice_id", "").trim()
            val nativeTts = discovered?.optBoolean("native_tts", false) == true ||
                caps?.optBoolean("native_tts", false) == true

            var avatarHash = ""
            var hasAvatar = false
            if (effectiveAvatar.isNotEmpty() || avatarPath.isNotEmpty()) {
                val relPath = (if (avatarPath.isNotEmpty()) avatarPath else "v1/external-agents/$id/avatar")
                    .trimStart('/')
                val pngBytes = executeGetBytes(context, relPath, MAX_AVATAR_BYTES)
                if (pngBytes != null && pngBytes.isNotEmpty()) {
                    hasAvatar = true
                    avatarHash = sha256Short(pngBytes)
                    val prevHash = hashPrefs.getString(id, "")
                    if (prevHash != avatarHash) {
                        val avatarReq = PutDataMapRequest.create("${WearBridgeStore.PATH_CODEC_AVATAR_DATA_PREFIX}$id").apply {
                            dataMap.putString("agentId", id)
                            dataMap.putString("avatarHash", avatarHash)
                            dataMap.putAsset("avatarAsset", Asset.createFromBytes(pngBytes))
                            dataMap.putLong("updatedAtMs", nowMs)
                        }.asPutDataRequest().setUrgent()
                        try {
                            Tasks.await(dataClient.putDataItem(avatarReq), 15, TimeUnit.SECONDS)
                            hashPrefs.edit().putString(id, avatarHash).apply()
                        } catch (t: Throwable) {
                            Log.w(TAG, "Failed pushing avatar DataItem for $id: ${t.message}")
                        }
                    }
                }
            }

            watchRoster.put(
                JSONObject()
                    .put("id", id)
                    .put("name", name)
                    .put("displayName", displayName)
                    .put("adapter", obj.optString("adapter", "openai"))
                    .put("isDefault", obj.optBoolean("is_default", false))
                    .put("threadMode", obj.optString("thread_mode", "main"))
                    .put("hasAvatar", hasAvatar)
                    .put("avatarHash", avatarHash)
                    .put("voiceId", effectiveVoice)
                    .put("nativeTts", nativeTts),
            )
        }

        activeAgentIds += BUILTIN_REMIND_AGENT_ID
        watchRoster.put(
            JSONObject()
                .put("id", BUILTIN_REMIND_AGENT_ID)
                .put("name", "reMIND")
                .put("displayName", "reMIND")
                .put("adapter", "builtin")
                .put("isDefault", !hasExplicitDefault && watchRoster.length() == 0)
                .put("threadMode", "main")
                .put("hasAvatar", false)
                .put("avatarHash", "")
                .put("voiceId", "")
                .put("nativeTts", false),
        )

        val removedIds = previousAgentIds - activeAgentIds
        if (removedIds.isNotEmpty()) {
            val editor = hashPrefs.edit()
            for (removed in removedIds) {
                editor.remove(removed)
                try {
                    val uri = Uri.Builder()
                        .scheme("wear")
                        .path("${WearBridgeStore.PATH_CODEC_AVATAR_DATA_PREFIX}$removed")
                        .build()
                    Tasks.await(dataClient.deleteDataItems(uri), 10, TimeUnit.SECONDS)
                } catch (_: Throwable) {
                }
            }
            editor.apply()
        }

        val rosterReq = PutDataMapRequest.create(WearBridgeStore.PATH_CODEC_AGENTS_DATA).apply {
            dataMap.putString("agentsJson", watchRoster.toString())
            dataMap.putLong("updatedAtMs", nowMs)
        }.asPutDataRequest().setUrgent()
        try {
            Tasks.await(dataClient.putDataItem(rosterReq), 15, TimeUnit.SECONDS)
            Log.i(TAG, "Synced ${watchRoster.length()} Codec agent(s) to Wear DataLayer")
        } catch (t: Throwable) {
            Log.w(TAG, "Failed pushing Codec roster DataItem: ${t.message}")
        }
        syncWatchInboxToWatch(context)
    }

    fun enqueueWatchInboxSync(context: Context, throttled: Boolean = false) {
        val now = System.currentTimeMillis()
        if (throttled && (now - lastInboxSyncMs) < INBOX_SYNC_THROTTLE_MS) return
        lastInboxSyncMs = now
        val appContext = context.applicationContext
        syncExecutor.execute {
            try {
                syncWatchInboxToWatch(appContext)
            } catch (t: Throwable) {
                Log.w(TAG, "Watch approval/ring inbox sync failed: ${t.message}")
            }
        }
    }

    private fun syncWatchInboxToWatch(context: Context) {
        val raw = executeGetString(context, "v1/approvals/watch-inbox") ?: return
        processWatchInboxJson(context, raw)
    }

    fun processWatchInboxJson(context: Context, raw: String) {
        val inbox = try {
            JSONObject(raw)
        } catch (t: Throwable) {
            Log.w(TAG, "Invalid /v1/approvals/watch-inbox JSON: ${t.message}")
            return
        }

        val pendingApprovals = inbox.optJSONArray("pending_approvals") ?: JSONArray()
        val watchApprovals = JSONArray()
        for (i in 0 until pendingApprovals.length()) {
            val item = pendingApprovals.optJSONObject(i) ?: continue
            val id = item.optString("id", "").trim()
            if (!VALID_ID_REGEX.matches(id)) continue
            watchApprovals.put(
                JSONObject()
                    .put("id", id)
                    .put("kind", item.optString("kind", "mcp_mutation"))
                    .put("agentId", item.optString("source_agent_id", ""))
                    .put("agentName", item.optString("source_agent_name", "Agent").ifBlank { "Agent" })
                    .put("title", item.optString("title", ""))
                    .put("summary", item.optString("summary", ""))
                    .put("actionType", item.optString("action_type", ""))
                    .put("scope", item.optString("scope", ""))
                    .put("arguments", item.optJSONObject("arguments") ?: JSONObject()),
            )
        }

        val nowMs = System.currentTimeMillis()
        val apprReq = PutDataMapRequest.create(WearBridgeStore.PATH_CODEC_APPROVALS_DATA).apply {
            dataMap.putString("approvalsJson", watchApprovals.toString())
            dataMap.putLong("updatedAtMs", nowMs)
        }.asPutDataRequest().setUrgent()
        try {
            Tasks.await(Wearable.getDataClient(context).putDataItem(apprReq), 15, TimeUnit.SECONDS)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed pushing pending approvals to watch: ${t.message}")
        }

        val pendingRings = inbox.optJSONArray("pending_rings") ?: JSONArray()
        if (pendingRings.length() == 0) return
        val seenPrefs = context.getSharedPreferences(PREFS_SEEN_RINGS, Context.MODE_PRIVATE)
        val watchNodeId = resolveWatchNodeId(context)
        val msgClient = Wearable.getMessageClient(context)
        for (i in 0 until pendingRings.length()) {
            val ring = pendingRings.optJSONObject(i) ?: continue
            val ringId = ring.optString("id", "").trim()
            if (!VALID_ID_REGEX.matches(ringId)) continue
            val agentId = ring.optString("agent_id", "").trim()
            val agentName = ring.optString("agent_name", "Agent").ifBlank { "Agent" }
            val reason = ring.optString("reason", "completed_work").trim()
            val title = ring.optString("title", "Incoming Codec").trim()
            val message = ring.optString("message", "").trim()
            val audioUrl = ring.optString("audio_url", "").trim()
            val audioContentType = ring.optString("audio_content_type", "").trim()
            val chatSessionId = ring.optString("chat_session_id", "").trim()
            val messageId = ring.optString("message_id", "").trim()
            val replyText = ring.optString("reply_text", "").trim()
            val priority = ring.optString("priority", "normal").trim()
            val sourceDevice = ring.optString("source_device", "").trim().lowercase()

            if (audioUrl.isNotEmpty() || replyText.isNotEmpty()) {
                putRingMeta(
                    ringId,
                    RingCallbackMeta(
                        agentId = agentId,
                        agentName = agentName,
                        audioUrl = audioUrl,
                        audioContentType = audioContentType,
                        replyText = replyText.ifEmpty { message },
                    ),
                )
            }
            if (isRingSeen(seenPrefs, ringId, nowMs)) continue

            val isCallLike = reason == "callback_ready" || priority == "urgent"
            val isWatchOriginated = sourceDevice == "watch"
            val isPhoneOriginated = sourceDevice == "phone"

            fun dispatchToWatch(nodeId: String): Boolean {
                val payload = JSONObject()
                    .put("id", ringId)
                    .put("agentId", agentId)
                    .put("agentName", agentName)
                    .put("reason", reason)
                    .put("title", title)
                    .put("message", message)
                    .put("approvalId", if (ring.isNull("approval_id")) "" else ring.optString("approval_id", ""))
                    .put("audioUrl", audioUrl)
                    .put("audioContentType", audioContentType)
                    .put("chatSessionId", chatSessionId)
                    .put("messageId", messageId)
                    .put("replyText", replyText)
                    .put("priority", priority)
                    .put("sourceDevice", sourceDevice)
                    .put("createdAtMs", nowMs)
                    .toString()
                    .toByteArray(Charsets.UTF_8)
                return try {
                    Tasks.await(msgClient.sendMessage(nodeId, WearBridgeStore.PATH_CODEC_RING, payload), 10, TimeUnit.SECONDS)
                    Log.i(TAG, "Dispatched Codec ring $ringId (reason=$reason, source=$sourceDevice) to watch node $nodeId")
                    true
                } catch (t: Throwable) {
                    Log.w(TAG, "Failed sending Codec ring $ringId to watch: ${t.message}")
                    false
                }
            }

            if (isWatchOriginated && watchNodeId != null) {
                stopCallbackPolling(agentId)
                if (dispatchToWatch(watchNodeId)) {
                    markRingSeen(seenPrefs, ringId, nowMs)
                    continue
                }
                // Watch delivery failed; fall back to phone so the user still gets the callback.
            }

            if (isCallLike || reason == "completed_work" || reason == "alert") {
                stopCallbackPolling(agentId)
                postIncomingPhoneCallNotification(
                    context = context,
                    ring = ring,
                    ringId = ringId,
                    agentName = agentName,
                    reason = reason,
                    title = title,
                    message = replyText.ifEmpty { message },
                    isCallLike = isCallLike,
                    watchConnected = watchNodeId != null && !isPhoneOriginated,
                )
            } else if (reason == "approval_pending") {
                postCallbackPhoneNotification(
                    context = context,
                    ringId = ringId,
                    agentName = agentName,
                    title = "Approval · $agentName",
                    message = title.ifBlank { message },
                )
            }

            if (watchNodeId == null || isPhoneOriginated || isWatchOriginated) {
                markRingSeen(seenPrefs, ringId, nowMs)
                continue
            }

            if (dispatchToWatch(watchNodeId)) {
                markRingSeen(seenPrefs, ringId, nowMs)
            }
        }
    }

    fun handleWatchApprovalDecision(context: Context, nodeId: String, rawJson: String) {
        val appContext = context.applicationContext
        turnExecutor.execute {
            val parsed = try {
                JSONObject(rawJson)
            } catch (_: Throwable) {
                return@execute
            }
            val approvalId = parsed.optString("approvalId", "").trim()
            val decision = parsed.optString("decision", "").trim()
            if (!VALID_ID_REGEX.matches(approvalId)) return@execute
            if (decision != "allow_once" && decision != "deny") {
                sendApprovalResult(appContext, nodeId, approvalId, false, decision, "", "Invalid wrist decision")
                return@execute
            }
            val body = JSONObject()
                .put("decision", decision)
                .put("decided_via", "watch")
                .toString()
            val resp = executePostJson(appContext, "v1/approvals/$approvalId/decision", body)
            if (resp == null) {
                sendApprovalResult(appContext, nodeId, approvalId, false, decision, "", "Server unreachable")
                return@execute
            }
            val (code, respBody) = resp
            if (code in 200..299) {
                val status = try {
                    JSONObject(respBody).optString("status", decision)
                } catch (_: Throwable) {
                    decision
                }
                sendApprovalResult(appContext, nodeId, approvalId, true, decision, status, "")
            } else {
                sendApprovalResult(
                    appContext,
                    nodeId,
                    approvalId,
                    false,
                    decision,
                    "",
                    extractErrorDetail(respBody, code),
                )
            }
            syncWatchInboxToWatch(appContext)
        }
    }

    fun handleWatchRingAck(context: Context, rawJson: String) {
        val appContext = context.applicationContext
        turnExecutor.execute {
            val parsed = try {
                JSONObject(rawJson)
            } catch (_: Throwable) {
                return@execute
            }
            val ringId = parsed.optString("ringId", "").trim()
            if (!VALID_ID_REGEX.matches(ringId)) return@execute
            cancelIncomingPhoneRingNotification(appContext, ringId)
            val status = if (parsed.optString("status", "acked") == "dismissed") "dismissed" else "acked"
            val body = JSONObject().put("status", status).toString()
            executePostJson(appContext, "v1/agent-rings/$ringId/ack", body)
        }
    }

    fun handleWatchRingAnswer(context: Context, nodeId: String, rawJson: String) {
        val appContext = context.applicationContext
        turnExecutor.execute {
            val parsed = try {
                JSONObject(rawJson)
            } catch (_: Throwable) {
                return@execute
            }
            val ringId = parsed.optString("ringId", "").trim()
            if (!VALID_ID_REGEX.matches(ringId)) return@execute
            cancelIncomingPhoneRingNotification(appContext, ringId)
            val cached = getRingMeta(ringId)
            val agentId = parsed.optString("agentId", "").trim().ifEmpty { cached?.agentId.orEmpty() }
            val audioUrl = parsed.optString("audioUrl", "").trim().ifEmpty { cached?.audioUrl.orEmpty() }
            val audioCt = parsed.optString("audioContentType", "").trim().ifEmpty { cached?.audioContentType.orEmpty() }.lowercase()
            val replyText = parsed.optString("replyText", "").trim().ifEmpty { cached?.replyText.orEmpty() }

            executePostJson(appContext, "v1/agent-rings/$ringId/ack", JSONObject().put("status", "acked").toString())

            val turnId = "ring_$ringId"
            val ext = if (audioCt.contains("wav")) "wav" else "mp3"
            var audioFile: File? = null
            try {
                if (audioUrl.isNotEmpty()) {
                    audioFile = downloadReplyAudio(appContext, turnId, audioUrl, ext)
                }
                val hasAudio = audioFile != null && audioFile.length() > 0L
                sendTurnEvent(
                    appContext,
                    nodeId,
                    turnId = turnId,
                    agentId = agentId,
                    event = "done",
                    replyText = replyText.take(280),
                    hasAudio = hasAudio,
                )
                if (hasAudio && audioFile != null) {
                    streamReplyAudioToWatch(appContext, nodeId, turnId, ext, audioFile)
                }
            } finally {
                audioFile?.delete()
            }
        }
    }

    fun cancelIncomingPhoneRingNotification(context: Context, ringId: String, dismissActivity: Boolean = true) {
        if (ringId.isBlank()) return
        if (dismissActivity) {
            IncomingAgentCallActivity.dismissIfShowing(ringId)
        }
        try {
            NotificationManagerCompat.from(context.applicationContext).cancel(ringId.hashCode())
        } catch (_: Throwable) {
        }
    }

    fun dismissRingFromPhone(context: Context, ringId: String, onDone: (() -> Unit)? = null) {
        if (!VALID_ID_REGEX.matches(ringId)) {
            onDone?.invoke()
            return
        }
        val appContext = context.applicationContext
        turnExecutor.execute {
            try {
                executePostJson(
                    appContext,
                    "v1/agent-rings/$ringId/ack",
                    JSONObject().put("status", "dismissed").toString(),
                )
            } finally {
                onDone?.invoke()
            }
        }
    }

    private fun postIncomingPhoneCallNotification(
        context: Context,
        ring: JSONObject,
        ringId: String,
        agentName: String,
        reason: String,
        title: String,
        message: String,
        isCallLike: Boolean,
        watchConnected: Boolean = false,
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        try {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && nm.getNotificationChannel(INCOMING_CALL_CHANNEL_ID) == null) {
                val ringtoneUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                    ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
                val audioAttrs = AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build()
                nm.createNotificationChannel(
                    NotificationChannel(
                        INCOMING_CALL_CHANNEL_ID,
                        "Incoming Agent Calls",
                        NotificationManager.IMPORTANCE_HIGH,
                    ).apply {
                        description = "Incoming voice calls from your external agents"
                        lockscreenVisibility = Notification.VISIBILITY_PRIVATE
                        enableVibration(true)
                        vibrationPattern = INCOMING_CALL_VIBRATION_MS
                        setSound(ringtoneUri, audioAttrs)
                    },
                )
            }

            // Full-screen and notification-tap open the dedicated ringing UI (never auto-answering).
            val ringScreenIntent = Intent(context, IncomingAgentCallActivity::class.java).apply {
                addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or
                        Intent.FLAG_ACTIVITY_SINGLE_TOP or
                        Intent.FLAG_ACTIVITY_NO_USER_ACTION,
                )
                putExtra(EXTRA_INCOMING_RING_JSON, ring.toString())
                putExtra(EXTRA_INCOMING_RING_ID, ringId)
            }
            val fullScreenPi = PendingIntent.getActivity(
                context,
                ("ringscreen_$ringId").hashCode(),
                ringScreenIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )

            // Explicit Answer action jumps directly into MainActivity to play speech and open voice mode.
            val answerIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)?.apply {
                addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or
                        Intent.FLAG_ACTIVITY_SINGLE_TOP or
                        Intent.FLAG_ACTIVITY_CLEAR_TOP,
                )
                putExtra(EXTRA_INCOMING_RING_JSON, ring.toString())
                putExtra(EXTRA_INCOMING_RING_ID, ringId)
            }
            val answerPi = answerIntent?.let {
                PendingIntent.getActivity(
                    context,
                    ringId.hashCode(),
                    it,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
            }

            val dismissIntent = Intent(context, PhoneCallActionReceiver::class.java).apply {
                action = PhoneCallActionReceiver.ACTION_DISMISS_RING
                putExtra(EXTRA_INCOMING_RING_ID, ringId)
            }
            val dismissPi = PendingIntent.getBroadcast(
                context,
                ("dismiss_$ringId").hashCode(),
                dismissIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )

            val headline = if (isCallLike) "$agentName is calling" else title.ifBlank { "$agentName is ready" }
            val body = if (title.isNotBlank() && message.isNotBlank() && title != message) {
                "$title · $message"
            } else {
                message.ifBlank { title.ifBlank { "Tap Answer to hear reply." } }
            }
            val publicVersion = NotificationCompat.Builder(context, INCOMING_CALL_CHANNEL_ID)
                .setSmallIcon(context.applicationInfo.icon)
                .setContentTitle(if (isCallLike) "$agentName is calling" else agentName)
                .setContentText(if (isCallLike) "Unlock to answer" else "Unlock to view update")
                .setCategory(if (isCallLike) NotificationCompat.CATEGORY_CALL else NotificationCompat.CATEGORY_MESSAGE)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .build()
            val builder = NotificationCompat.Builder(context, INCOMING_CALL_CHANNEL_ID)
                .setSmallIcon(context.applicationInfo.icon)
                .setContentTitle(headline)
                .setContentText(body)
                .setStyle(NotificationCompat.BigTextStyle().bigText(body))
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setCategory(if (isCallLike) NotificationCompat.CATEGORY_CALL else NotificationCompat.CATEGORY_MESSAGE)
                .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                .setPublicVersion(publicVersion)
                .setLocalOnly(watchConnected)
                .setAutoCancel(true)
                .setOngoing(isCallLike)
                .setTimeoutAfter(INCOMING_CALL_TIMEOUT_MS)
                .setVibrate(INCOMING_CALL_VIBRATION_MS)
                .setContentIntent(if (isCallLike) fullScreenPi else (answerPi ?: fullScreenPi))
                .apply {
                    if (isCallLike) {
                        setFullScreenIntent(fullScreenPi, true)
                    }
                    if (answerPi != null) {
                        addAction(0, if (isCallLike) "Answer" else "Open", answerPi)
                    }
                    addAction(0, "Later", dismissPi)
                }
            val notif = builder.build()
            if (isCallLike) {
                notif.flags = notif.flags or Notification.FLAG_INSISTENT
            }
            NotificationManagerCompat.from(context).notify(ringId.hashCode(), notif)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed posting incoming phone call notification: ${t.message}")
        }
    }

    private fun postCallbackPhoneNotification(
        context: Context,
        ringId: String,
        agentName: String,
        title: String,
        message: String,
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        try {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && nm.getNotificationChannel(CALLBACK_CHANNEL_ID) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        CALLBACK_CHANNEL_ID,
                        "Agent Callbacks",
                        NotificationManager.IMPORTANCE_HIGH,
                    ).apply {
                        description = "Spoken and text reports when an agent finishes background work"
                    },
                )
            }
            val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
            val pendingIntent = launchIntent?.let {
                PendingIntent.getActivity(
                    context,
                    ringId.hashCode(),
                    it,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
            }
            val body = message.ifBlank { "Reply ready in chat." }
            val publicVersion = NotificationCompat.Builder(context, CALLBACK_CHANNEL_ID)
                .setSmallIcon(context.applicationInfo.icon)
                .setContentTitle(agentName)
                .setContentText("Unlock to view update")
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .build()
            val notif = NotificationCompat.Builder(context, CALLBACK_CHANNEL_ID)
                .setSmallIcon(context.applicationInfo.icon)
                .setContentTitle(title.ifBlank { "$agentName is ready" })
                .setContentText(body)
                .setStyle(NotificationCompat.BigTextStyle().bigText(body))
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
                .setPublicVersion(publicVersion)
                .setAutoCancel(true)
                .apply { if (pendingIntent != null) setContentIntent(pendingIntent) }
                .build()
            NotificationManagerCompat.from(context).notify(ringId.hashCode(), notif)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed posting callback phone notification: ${t.message}")
        }
    }

    private fun resolveWatchNodeId(context: Context): String? {
        return try {
            val nodes = Tasks.await(Wearable.getNodeClient(context).connectedNodes, 10, TimeUnit.SECONDS)
            (nodes.firstOrNull { it.isNearby } ?: nodes.firstOrNull())?.id
        } catch (_: Throwable) {
            WearBridgeStore.lastNodeId(context)
        }
    }

    private fun sendApprovalResult(
        context: Context,
        nodeId: String,
        approvalId: String,
        ok: Boolean,
        decision: String,
        status: String,
        message: String,
    ) {
        val payload = JSONObject()
            .put("approvalId", approvalId)
            .put("ok", ok)
            .put("decision", decision)
            .put("status", status)
            .put("message", message)
            .toString()
            .toByteArray(Charsets.UTF_8)
        Wearable.getMessageClient(context)
            .sendMessage(nodeId, WearBridgeStore.PATH_CODEC_APPROVAL_RESULT, payload)
            .addOnFailureListener { e ->
                Log.w(TAG, "Failed sending approval result ($approvalId) to watch: ${e.message}")
            }
    }

    private fun executePostJson(context: Context, relativePath: String, jsonBody: String): Pair<Int, String>? {
        var auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = false) ?: return null
        for (attempt in 0..1) {
            val req = Request.Builder()
                .url("${auth.baseUrl}${relativePath.trimStart('/')}")
                .header("Authorization", "Bearer ${auth.accessToken}")
                .header("Content-Type", "application/json")
                .header("X-App-Platform", "android")
                .header("X-Omi-Device-Model", "WearOS")
                .post(jsonBody.toRequestBody(JSON_MEDIA_TYPE))
                .build()
            try {
                WearBridgeStore.codecHttpClient.newCall(req).execute().use { resp ->
                    if (resp.code == 401 && attempt == 0) {
                        auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = true) ?: return null
                        return@use
                    }
                    return resp.code to resp.body?.string().orEmpty()
                }
            } catch (t: Throwable) {
                Log.w(TAG, "POST $relativePath failed: ${t.message}")
                return null
            }
        }
        return null
    }

    private fun processVoiceTurn(
        context: Context,
        nodeId: String,
        meta: TurnAudioMeta,
        audioFile: File,
    ) {
        var downloadedReplyAudio: File? = null
        try {
            if (consumeTurnCancelled(meta.turnId)) return

            sendTurnEvent(
                context,
                nodeId,
                turnId = meta.turnId,
                agentId = meta.agentId,
                event = "connecting",
                statusText = "Connecting...",
            )

            var auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = false)
            if (auth == null) {
                sendTurnEvent(
                    context,
                    nodeId,
                    turnId = meta.turnId,
                    agentId = meta.agentId,
                    event = "error",
                    error = "Sign in on phone to use Codec",
                )
                return
            }

            var response = executeVoiceTurnCall(auth, meta, audioFile)
            if (response != null && response.code == 401) {
                response.close()
                auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = true)
                if (auth == null) {
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "error",
                        error = "Phone session expired",
                    )
                    return
                }
                response = executeVoiceTurnCall(auth, meta, audioFile)
            }

            if (response == null) {
                if (!consumeTurnCancelled(meta.turnId)) {
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "error",
                        error = "Unable to reach server",
                    )
                }
                return
            }

            response.use { resp ->
                if (!resp.isSuccessful) {
                    val detail = extractErrorDetail(resp.body?.string().orEmpty(), resp.code)
                    if (resp.code == 401) {
                        WearBridgeStore.notifyAuthNeeded(context)
                    }
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "error",
                        error = detail,
                    )
                    return
                }

                val contentType = resp.header("Content-Type").orEmpty().lowercase()
                if (contentType.contains("text/event-stream")) {
                    downloadedReplyAudio = handleSseResponse(context, nodeId, meta, resp)
                } else {
                    downloadedReplyAudio = handleJsonResponse(context, nodeId, meta, resp.body?.string().orEmpty())
                }
            }
        } catch (t: Throwable) {
            if (!consumeTurnCancelled(meta.turnId)) {
                Log.w(TAG, "Voice turn ${meta.turnId} failed: ${t.message}")
                sendTurnEvent(
                    context,
                    nodeId,
                    turnId = meta.turnId,
                    agentId = meta.agentId,
                    event = "error",
                    error = t.message?.take(80) ?: "Voice turn error",
                )
            }
        } finally {
            activeCalls.remove(meta.turnId)
            consumeTurnCancelled(meta.turnId)
            audioFile.delete()
            downloadedReplyAudio?.delete()
        }
    }

    private fun executeVoiceTurnCall(
        auth: WearBridgeStore.AuthContext,
        meta: TurnAudioMeta,
        audioFile: File,
    ): Response? {
        val mediaType = if (meta.ext == "ogg") "audio/ogg".toMediaType() else "audio/wav".toMediaType()
        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("file", "${meta.turnId}.${meta.ext}", audioFile.asRequestBody(mediaType))
            .build()
        val url = "${auth.baseUrl}v1/external-agents/${meta.agentId}/voice-turn" +
            "?stream=true&stream_audio=true&include_audio=true&response_format=mp3&source_device=watch"
        val req = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer ${auth.accessToken}")
            .header("Accept", "text/event-stream, application/json")
            .header("X-App-Platform", "android")
            .header("X-Omi-Device-Model", "WearOS")
            .post(body)
            .build()
        val call = WearBridgeStore.codecHttpClient.newCall(req)
        activeCalls[meta.turnId] = call
        return try {
            call.execute()
        } catch (t: Throwable) {
            if (isTurnCancelled(meta.turnId)) null else throw t
        }
    }

    private fun handleSseResponse(
        context: Context,
        nodeId: String,
        meta: TurnAudioMeta,
        resp: Response,
    ): File? {
        val stream = resp.body?.byteStream() ?: return null
        val reader = BufferedReader(InputStreamReader(stream, Charsets.UTF_8))

        var currentEvent = "message"
        val dataLines = StringBuilder()
        val deltaAccum = StringBuilder()
        var lastDeltaSentAt = 0L
        var replyAudioFile: File? = null
        var replyAudioExt = "mp3"
        var streamedChunkCount = 0
        var doneSent = false

        fun flushFrame() {
            if (dataLines.isEmpty()) return
            val rawData = dataLines.toString().trim()
            dataLines.setLength(0)
            val eventType = currentEvent
            currentEvent = "message"
            if (rawData.isEmpty() || isTurnCancelled(meta.turnId)) return
            val json = try {
                JSONObject(rawData)
            } catch (_: Throwable) {
                return
            }

            fun JSONObject.optCleanString(key: String): String {
                if (isNull(key)) return ""
                val raw = optString(key, "").trim()
                return if (raw.equals("null", ignoreCase = true)) "" else raw
            }

            when (eventType) {
                "transcript" -> {
                    val transcript = json.optCleanString("transcript")
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "transcript",
                        transcript = transcript,
                        statusText = "Thinking...",
                    )
                }
                "status" -> {
                    val text = json.optCleanString("text")
                    if (text.isNotEmpty()) {
                        sendTurnEvent(
                            context,
                            nodeId,
                            turnId = meta.turnId,
                            agentId = meta.agentId,
                            event = "status",
                            statusText = text.take(120),
                        )
                    }
                }
                "tool" -> {
                    val text = json.optCleanString("text").ifBlank {
                        val toolName = json.optCleanString("tool_name")
                        if (toolName.isNotEmpty()) "Running $toolName..." else ""
                    }
                    if (text.isNotEmpty()) {
                        sendTurnEvent(
                            context,
                            nodeId,
                            turnId = meta.turnId,
                            agentId = meta.agentId,
                            event = "status",
                            statusText = text.take(120),
                        )
                    }
                }
                "delta" -> {
                    val chunk = if (json.isNull("text")) "" else json.optString("text", "")
                    if (chunk.isNotEmpty()) {
                        deltaAccum.append(chunk)
                        val now = System.currentTimeMillis()
                        if (now - lastDeltaSentAt >= DELTA_THROTTLE_MS) {
                            lastDeltaSentAt = now
                            sendTurnEvent(
                                context,
                                nodeId,
                                turnId = meta.turnId,
                                agentId = meta.agentId,
                                event = "delta",
                                replyText = deltaAccum.toString().takeLast(180),
                            )
                        }
                    }
                }
                "approval_request" -> {
                    enqueueWatchInboxSync(context, throttled = false)
                }
                "audio_chunk" -> {
                    val chunkIndex = json.optInt("chunk_index", -1)
                    val isFinal = json.optBoolean("final", false)
                    val chunkText = json.optCleanString("text")
                    val audioUrl = json.optCleanString("audio_url")
                    val audioB64 = json.optCleanString("audio_base64")
                    val audioCt = json.optCleanString("audio_content_type").lowercase()
                    val chunkExt = if (audioCt.contains("wav")) "wav" else "mp3"
                    if (chunkIndex >= 0 && !isTurnCancelled(meta.turnId)) {
                        var chunkFile: File? = null
                        if (audioB64.isNotEmpty()) {
                            chunkFile = decodeInlineReplyAudio(context, "${meta.turnId}_c$chunkIndex", audioB64, chunkExt)
                        }
                        if (chunkFile == null && audioUrl.isNotEmpty()) {
                            chunkFile = downloadReplyAudio(context, "${meta.turnId}_c$chunkIndex", audioUrl, chunkExt)
                        }
                        if (chunkFile != null && chunkFile.length() > 0L) {
                            streamedChunkCount++
                            if (chunkText.isNotEmpty() || deltaAccum.isNotEmpty()) {
                                val captionSoFar = deltaAccum.toString().trim().ifEmpty { chunkText }
                                sendTurnEvent(
                                    context,
                                    nodeId,
                                    turnId = meta.turnId,
                                    agentId = meta.agentId,
                                    event = "delta",
                                    replyText = captionSoFar.take(280),
                                )
                            }
                            val fileToSend = chunkFile
                            replyChunkExecutor.execute {
                                try {
                                    if (!isTurnCancelled(meta.turnId)) {
                                        streamReplyChunkToWatch(
                                            context,
                                            nodeId,
                                            meta.turnId,
                                            chunkIndex,
                                            isFinal,
                                            chunkExt,
                                            fileToSend,
                                        )
                                    }
                                } finally {
                                    fileToSend.delete()
                                }
                            }
                        } else {
                            chunkFile?.delete()
                        }
                    }
                }
                "audio" -> {
                    val audioUrl = json.optCleanString("audio_url")
                    val audioB64 = json.optCleanString("audio_base64")
                    val audioCt = json.optCleanString("audio_content_type").lowercase()
                    replyAudioExt = if (audioCt.contains("wav")) "wav" else "mp3"
                    if (audioB64.isNotEmpty()) {
                        replyAudioFile = decodeInlineReplyAudio(context, meta.turnId, audioB64, replyAudioExt)
                    }
                    if (replyAudioFile == null && audioUrl.isNotEmpty()) {
                        replyAudioFile = downloadReplyAudio(context, meta.turnId, audioUrl, replyAudioExt)
                    }
                }
                "delegated" -> {
                    startCallbackPolling(context, meta.agentId)
                }
                "done" -> {
                    doneSent = true
                    val replyText = json.optCleanString("reply_text").ifBlank { deltaAccum.toString().trim() }
                    val transcript = json.optCleanString("transcript")
                    val delegated = json.optBoolean("delegated", false)
                    val jobId = json.optCleanString("job_id").ifEmpty { null }
                    val ttsSource = json.optCleanString("tts_source").ifEmpty { null }
                    val ttsVoice = json.optCleanString("tts_voice_id").ifEmpty { null }
                    val ttsError = json.optCleanString("tts_error").ifEmpty { null }
                    if (delegated) {
                        startCallbackPolling(context, meta.agentId)
                    }
                    val useStreamedChunks = streamedChunkCount > 0
                    if (!useStreamedChunks && replyAudioFile == null) {
                        val fallbackB64 = json.optCleanString("audio_base64")
                        val fallbackUrl = json.optCleanString("audio_url")
                        val audioCt = json.optCleanString("audio_content_type").lowercase()
                        replyAudioExt = if (audioCt.contains("wav")) "wav" else "mp3"
                        if (fallbackB64.isNotEmpty()) {
                            replyAudioFile = decodeInlineReplyAudio(context, meta.turnId, fallbackB64, replyAudioExt)
                        }
                        if (replyAudioFile == null && fallbackUrl.isNotEmpty()) {
                            replyAudioFile = downloadReplyAudio(context, meta.turnId, fallbackUrl, replyAudioExt)
                        }
                    }
                    val hasAudio = useStreamedChunks || (replyAudioFile != null && replyAudioFile!!.length() > 0L)
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "done",
                        transcript = transcript,
                        replyText = replyText.take(280),
                        hasAudio = hasAudio,
                        streamedAudioChunks = if (useStreamedChunks) streamedChunkCount else 0,
                        delegated = delegated,
                        jobId = jobId,
                        ttsSource = ttsSource,
                        ttsVoiceId = ttsVoice,
                        ttsError = ttsError,
                    )
                    val audioToStream = replyAudioFile
                    if (!useStreamedChunks && hasAudio && audioToStream != null && !isTurnCancelled(meta.turnId)) {
                        streamReplyAudioToWatch(context, nodeId, meta.turnId, replyAudioExt, audioToStream)
                    }
                }
                "error" -> {
                    doneSent = true
                    val errMsg = json.optString("message", "").ifBlank {
                        json.optString("error", "Voice turn failed")
                    }.trim()
                    sendTurnEvent(
                        context,
                        nodeId,
                        turnId = meta.turnId,
                        agentId = meta.agentId,
                        event = "error",
                        error = errMsg.take(120),
                    )
                }
            }
        }

        while (true) {
            val line = reader.readLine() ?: break
            if (isTurnCancelled(meta.turnId)) break
            when {
                line.isEmpty() -> flushFrame()
                line.startsWith("event:") -> currentEvent = line.removePrefix("event:").trim()
                line.startsWith("data:") -> {
                    if (dataLines.isNotEmpty()) dataLines.append('\n')
                    dataLines.append(line.removePrefix("data:").trim())
                }
            }
        }
        flushFrame()

        if (!doneSent && !isTurnCancelled(meta.turnId)) {
            val fallbackReply = deltaAccum.toString().trim()
            if (fallbackReply.isNotEmpty()) {
                sendTurnEvent(
                    context,
                    nodeId,
                    turnId = meta.turnId,
                    agentId = meta.agentId,
                    event = "done",
                    replyText = fallbackReply.take(280),
                    hasAudio = false,
                )
            } else {
                sendTurnEvent(
                    context,
                    nodeId,
                    turnId = meta.turnId,
                    agentId = meta.agentId,
                    event = "error",
                    error = "Empty response from agent",
                )
            }
        }

        return replyAudioFile
    }

    private fun handleJsonResponse(
        context: Context,
        nodeId: String,
        meta: TurnAudioMeta,
        body: String,
    ): File? {
        val json = try {
            JSONObject(body)
        } catch (_: Throwable) {
            sendTurnEvent(
                context,
                nodeId,
                turnId = meta.turnId,
                agentId = meta.agentId,
                event = "error",
                error = "Invalid server response",
            )
            return null
        }

        val replyText = json.optString("reply_text", "").trim()
        val transcript = json.optString("transcript", "").trim()
        val delegated = json.optBoolean("delegated", false)
        val jobId = json.optString("job_id", "").trim().ifEmpty { null }
        if (delegated) {
            startCallbackPolling(context, meta.agentId)
        }
        val audioUrl = json.optString("audio_url", "").trim()
        val audioB64 = json.optString("audio_base64", "").trim()
        val audioCt = json.optString("audio_content_type", "").lowercase()
        val replyExt = if (audioCt.contains("wav")) "wav" else "mp3"
        val replyFile = (if (audioB64.isNotEmpty()) decodeInlineReplyAudio(context, meta.turnId, audioB64, replyExt) else null)
            ?: if (audioUrl.isNotEmpty()) downloadReplyAudio(context, meta.turnId, audioUrl, replyExt) else null
        val hasAudio = replyFile != null && replyFile.length() > 0L

        sendTurnEvent(
            context,
            nodeId,
            turnId = meta.turnId,
            agentId = meta.agentId,
            event = "done",
            transcript = transcript,
            replyText = replyText.take(280),
            hasAudio = hasAudio,
            delegated = delegated,
            jobId = jobId,
            ttsSource = json.optString("tts_source", "").trim().ifEmpty { null },
            ttsVoiceId = json.optString("tts_voice_id", "").trim().ifEmpty { null },
            ttsError = json.optString("tts_error", "").trim().ifEmpty { null },
        )
        if (hasAudio && replyFile != null && !isTurnCancelled(meta.turnId)) {
            streamReplyAudioToWatch(context, nodeId, meta.turnId, replyExt, replyFile)
        }
        return replyFile
    }

    private fun decodeInlineReplyAudio(
        context: Context,
        turnId: String,
        audioBase64: String,
        ext: String,
    ): File? {
        val bytes = try {
            Base64.decode(audioBase64, Base64.DEFAULT)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed decoding inline reply audio base64: ${t.message}")
            return null
        }
        if (bytes.isEmpty()) return null
        val out = File(WearBridgeStore.stagingDir(context), "reply_${turnId}_${System.nanoTime()}.$ext")
        return try {
            FileOutputStream(out).use { it.write(bytes) }
            out
        } catch (t: Throwable) {
            out.delete()
            Log.w(TAG, "Failed writing inline reply audio temp file: ${t.message}")
            null
        }
    }

    private fun downloadReplyAudio(
        context: Context,
        turnId: String,
        audioUrl: String,
        ext: String,
    ): File? {
        val cleaned = audioUrl.trim()
        if (!VOICE_AUDIO_PATH_REGEX.matches(cleaned)) {
            Log.w(TAG, "Refused unsafe reply audio path for turn=$turnId")
            return null
        }
        val relPath = cleaned.trimStart('/')
        val bytes = executeGetBytes(context, relPath, 15 * 1024 * 1024) ?: return null
        if (bytes.isEmpty()) return null
        val out = File(WearBridgeStore.stagingDir(context), "reply_${turnId}_${System.nanoTime()}.$ext")
        return try {
            FileOutputStream(out).use { it.write(bytes) }
            out
        } catch (t: Throwable) {
            out.delete()
            Log.w(TAG, "Failed writing reply audio temp file: ${t.message}")
            null
        }
    }

    private fun streamReplyAudioToWatch(
        context: Context,
        nodeId: String,
        turnId: String,
        ext: String,
        file: File,
    ) {
        streamFileToWatchPath(
            context,
            nodeId,
            "${WearBridgeStore.PATH_CODEC_REPLY_AUDIO_PREFIX}$turnId/$ext",
            file,
        )
    }

    private fun streamReplyChunkToWatch(
        context: Context,
        nodeId: String,
        turnId: String,
        chunkIndex: Int,
        isFinal: Boolean,
        ext: String,
        file: File,
    ) {
        val flag = if (isFinal) "1" else "0"
        streamFileToWatchPath(
            context,
            nodeId,
            "${WearBridgeStore.PATH_CODEC_REPLY_CHUNK_PREFIX}$turnId/$chunkIndex/$flag/$ext",
            file,
        )
    }

    private fun streamFileToWatchPath(
        context: Context,
        nodeId: String,
        path: String,
        file: File,
    ) {
        val channelClient = Wearable.getChannelClient(context)
        val channel = try {
            Tasks.await(channelClient.openChannel(nodeId, path), 15, TimeUnit.SECONDS)
        } catch (t: Throwable) {
            Log.w(TAG, "Failed opening reply audio channel ($path): ${t.message}")
            return
        }
        try {
            val out = Tasks.await(channelClient.getOutputStream(channel), 15, TimeUnit.SECONDS)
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
        } catch (t: Throwable) {
            Log.w(TAG, "Failed streaming reply audio ($path): ${t.message}")
        } finally {
            try {
                Tasks.await(channelClient.close(channel), 10, TimeUnit.SECONDS)
            } catch (_: Throwable) {
            }
        }
    }

    private fun sendTurnEvent(
        context: Context,
        nodeId: String,
        turnId: String,
        agentId: String,
        event: String,
        transcript: String = "",
        statusText: String = "",
        replyText: String = "",
        hasAudio: Boolean = false,
        streamedAudioChunks: Int = 0,
        delegated: Boolean = false,
        jobId: String? = null,
        ttsSource: String? = null,
        ttsVoiceId: String? = null,
        ttsError: String? = null,
        error: String? = null,
    ) {
        val payload = JSONObject()
            .put("turnId", turnId)
            .put("agentId", agentId)
            .put("event", event)
            .put("transcript", transcript)
            .put("statusText", statusText)
            .put("replyText", replyText)
            .put("hasAudio", hasAudio)
            .put("delegated", delegated)
        if (streamedAudioChunks > 0) payload.put("streamedAudioChunks", streamedAudioChunks)
        jobId?.let { payload.put("jobId", it) }
        ttsSource?.let { payload.put("ttsSource", it) }
        ttsVoiceId?.let { payload.put("ttsVoiceId", it) }
        ttsError?.let { payload.put("ttsError", it) }
        error?.let { payload.put("error", it) }

        Wearable.getMessageClient(context)
            .sendMessage(nodeId, WearBridgeStore.PATH_CODEC_TURN_EVENT, payload.toString().toByteArray(Charsets.UTF_8))
            .addOnFailureListener { e ->
                Log.w(TAG, "Failed sending Codec turn event ($event) to watch: ${e.message}")
            }
    }

    private fun executeGetString(context: Context, relativePath: String): String? {
        val bytes = executeGetBytes(context, relativePath, 2 * 1024 * 1024) ?: return null
        return String(bytes, Charsets.UTF_8)
    }

    private fun executeGetBytes(context: Context, relativePath: String, maxBytes: Int): ByteArray? {
        var auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = false) ?: return null
        for (attempt in 0..1) {
            val req = Request.Builder()
                .url("${auth.baseUrl}${relativePath.trimStart('/')}")
                .header("Authorization", "Bearer ${auth.accessToken}")
                .header("X-App-Platform", "android")
                .header("X-Omi-Device-Model", "WearOS")
                .get()
                .build()
            try {
                WearBridgeStore.codecHttpClient.newCall(req).execute().use { resp ->
                    if (resp.code == 401 && attempt == 0) {
                        auth = WearBridgeStore.resolveAuthContext(context, forceRefresh = true) ?: return null
                        return@use
                    }
                    if (!resp.isSuccessful) {
                        return null
                    }
                    val bytes = resp.body?.bytes() ?: return null
                    return if (bytes.size <= maxBytes) bytes else null
                }
            } catch (t: Throwable) {
                Log.w(TAG, "GET $relativePath failed: ${t.message}")
                return null
            }
        }
        return null
    }

    private fun extractErrorDetail(body: String, statusCode: Int): String {
        try {
            val obj = JSONObject(body)
            val detail = obj.optString("detail", "").trim()
            if (detail.isNotEmpty()) return detail.take(100)
        } catch (_: Throwable) {
        }
        return when (statusCode) {
            401 -> "Sign in required on phone"
            404 -> "Agent not found"
            422 -> "No speech detected"
            else -> "Server error (HTTP $statusCode)"
        }
    }

    private fun sha256Short(bytes: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
        val sb = StringBuilder(16)
        for (i in 0 until 8) {
            sb.append("%02x".format(digest[i]))
        }
        return sb.toString()
    }
}
