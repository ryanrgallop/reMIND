package com.friend.ios.wear

import android.content.Context
import android.util.Log
import com.google.android.gms.wearable.ChannelClient
import com.google.android.gms.wearable.Wearable
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

object WearBridgeStore {
    private const val TAG = "RemindWearBridge"
    private const val PREFS = "remind_wear_bridge_prefs"
    private const val KEY_STATE_JSON = "last_watch_state_json"
    private const val KEY_NODE_ID = "last_watch_node_id"
    private const val KEY_NODE_NAME = "last_watch_node_name"
    private const val KEY_BASE_URL = "auth_base_url"
    private const val KEY_ACCESS_TOKEN = "auth_access_token"
    private const val KEY_REFRESH_TOKEN = "auth_refresh_token"
    private const val KEY_BACKGROUND_CALLS_ENABLED = "background_calls_enabled"
    private const val STALE_STAGING_MS = 10 * 60 * 1000L

    const val PATH_STATE = "/remind/state"
    const val PATH_CONFIG_DATA = "/remind/config"
    const val PATH_AUDIO_CHUNK_PREFIX = "/remind/audio-chunk/"
    const val PATH_AUDIO_ACK_PREFIX = "/remind/audio-ack/"
    const val PATH_AUDIO_REJECT_PREFIX = "/remind/audio-reject/"
    const val PATH_CMD_START = "/remind/cmd/start"
    const val PATH_CMD_STOP = "/remind/cmd/stop"
    const val PATH_CMD_SYNC = "/remind/cmd/sync"
    const val PATH_CMD_CONFIG = "/remind/cmd/config"
    const val PATH_CMD_PING = "/remind/cmd/ping"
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

    private val BIN_PATTERN = Regex("""^audio_wear_[a-z0-9_]+_\d+\.bin$""")
    private val OCTET_STREAM = "application/octet-stream".toMediaType()
    private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()

    private sealed class RefreshResult {
        data class Refreshed(val accessToken: String) : RefreshResult()
        object Terminal : RefreshResult()
        object Transient : RefreshResult()
    }

    data class PendingReceive(
        val nodeId: String,
        val filename: String,
        val partFile: File,
        val openedAtMs: Long = System.currentTimeMillis(),
    )

    private data class PostResult(
        val code: Int,
        val bodySnippet: String = "",
    )

    private val httpClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .build()
    }

    internal val codecHttpClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .build()
    }

    internal data class AuthContext(
        val baseUrl: String,
        val accessToken: String,
    )

    internal fun resolveAuthContext(context: Context, forceRefresh: Boolean = false): AuthContext? {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val baseUrl = prefs.getString(KEY_BASE_URL, "").orEmpty().trim()
        var token = prefs.getString(KEY_ACCESS_TOKEN, "").orEmpty().trim()
        val refreshToken = prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().trim()
        if (baseUrl.isEmpty() || (token.isEmpty() && refreshToken.isEmpty())) {
            emitEvent(
                mapOf(
                    "type" to "authNeeded",
                    "pendingInboxCount" to pendingInboxFiles(context).size,
                ),
            )
            return null
        }
        if ((forceRefresh || token.isEmpty()) && refreshToken.isNotEmpty()) {
            when (val r = refreshCompanionToken(context, baseUrl, refreshToken)) {
                is RefreshResult.Refreshed -> token = r.accessToken
                RefreshResult.Terminal -> {
                    clearStoredCompanionCredentials(context)
                    emitEvent(
                        mapOf(
                            "type" to "authNeeded",
                            "pendingInboxCount" to pendingInboxFiles(context).size,
                        ),
                    )
                    return null
                }
                RefreshResult.Transient -> return null
            }
        }
        if (token.isEmpty()) return null
        return AuthContext(baseUrl = baseUrl, accessToken = token)
    }

    internal fun notifyAuthNeeded(context: Context) {
        emitEvent(
            mapOf(
                "type" to "authNeeded",
                "pendingInboxCount" to pendingInboxFiles(context).size,
            ),
        )
    }

    private val eventListener = AtomicReference<((Map<String, Any?>) -> Unit)?>(null)
    private val pendingReceives = ConcurrentHashMap<String, PendingReceive>()
    private val uploadLock = Any()

    fun setEventListener(listener: ((Map<String, Any?>) -> Unit)?) {
        eventListener.set(listener)
    }

    fun emitEvent(event: Map<String, Any?>) {
        eventListener.get()?.invoke(event)
    }

    fun inboxDir(context: Context): File = File(context.filesDir, "wear_inbox").apply { mkdirs() }

    fun stagingDir(context: Context): File = File(context.filesDir, "wear_staging").apply { mkdirs() }

    fun isValidChunkName(name: String): Boolean = BIN_PATTERN.matches(name)

    private fun channelKey(channel: ChannelClient.Channel): String = "${channel.nodeId}|${channel.path}"

    fun registerPendingReceive(
        channel: ChannelClient.Channel,
        nodeId: String,
        filename: String,
        partFile: File,
    ) {
        val prev = pendingReceives.put(
            channelKey(channel),
            PendingReceive(nodeId = nodeId, filename = filename, partFile = partFile),
        )
        if (prev != null && prev.partFile != partFile) {
            prev.partFile.delete()
        }
    }

    fun takePendingReceive(channel: ChannelClient.Channel): PendingReceive? =
        pendingReceives.remove(channelKey(channel))

    fun sweepStaleStaging(context: Context) {
        val cutoff = System.currentTimeMillis() - STALE_STAGING_MS
        val activeFiles = pendingReceives.values.map { it.partFile.name }.toSet()
        stagingDir(context).listFiles().orEmpty().forEach { file ->
            if (file.isFile && file.name !in activeFiles && file.lastModified() < cutoff) {
                file.delete()
            }
        }
    }

    /**
     * Atomically commits a completed watch transfer into `wear_inbox`, immediately ACKs the watch
     * so Bluetooth handoff never blocks on Tailscale/auth/backend availability, and schedules
     * WorkManager to upload the inbox asynchronously.
     */
    fun commitReceivedChunk(context: Context, nodeId: String, filename: String, partFile: File): Boolean {
        val appContext = context.applicationContext
        val targetFile = File(inboxDir(appContext), filename)
        val moved = try {
            if (targetFile.exists()) targetFile.delete()
            if (partFile.renameTo(targetFile)) {
                true
            } else {
                partFile.copyTo(targetFile, overwrite = true)
                partFile.delete()
                targetFile.exists() && targetFile.length() > 0L
            }
        } catch (t: Throwable) {
            Log.e(TAG, "Failed moving staged chunk $filename into wear_inbox: ${t.message}", t)
            partFile.delete()
            false
        }
        if (!moved) return false

        Log.i(TAG, "Received watch chunk ${targetFile.name} (${targetFile.length()} bytes); ACKing watch")
        if (nodeId.isNotEmpty()) {
            sendAck(appContext, nodeId, filename, accepted = true)
        }
        emitEvent(
            mapOf(
                "type" to "chunkReceived",
                "filename" to filename,
                "pendingInboxCount" to pendingInboxFiles(appContext).size,
            ),
        )
        WearInboxUploadWorker.enqueueOnChunkReceived(appContext)
        return true
    }

    fun saveWatchState(context: Context, nodeId: String, stateJson: String) {
        val deviceName = try {
            JSONObject(stateJson).optString("deviceName", "")
        } catch (_: Throwable) {
            ""
        }
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_NODE_ID, nodeId)
            .putString(KEY_STATE_JSON, stateJson)
            .apply {
                if (deviceName.isNotEmpty()) putString(KEY_NODE_NAME, deviceName)
            }
            .apply()
        emitEvent(
            mapOf(
                "type" to "state",
                "nodeId" to nodeId,
                "stateJson" to stateJson,
                "pendingInboxCount" to pendingInboxFiles(context).size,
            ),
        )
    }

    fun lastStateJson(context: Context): String? =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_STATE_JSON, null)

    fun lastNodeId(context: Context): String? =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_NODE_ID, null)

    fun lastNodeName(context: Context): String? =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_NODE_NAME, null)

    fun hasRefreshToken(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString(KEY_REFRESH_TOKEN, "")
            .orEmpty()
            .isNotBlank()

    fun hasStoredAuth(context: Context): Boolean {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val baseUrl = prefs.getString(KEY_BASE_URL, "").orEmpty().trim()
        val token = prefs.getString(KEY_ACCESS_TOKEN, "").orEmpty().trim()
        val refresh = prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().trim()
        return baseUrl.isNotEmpty() && (token.isNotEmpty() || refresh.isNotEmpty())
    }

    fun isBackgroundCallsEnabled(context: Context): Boolean =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(KEY_BACKGROUND_CALLS_ENABLED, true)

    fun setBackgroundCallsEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_BACKGROUND_CALLS_ENABLED, enabled)
            .commit()
    }

    fun saveAuthContext(
        context: Context,
        baseUrl: String,
        accessToken: String,
        refreshToken: String? = null,
    ) {
        val normalized = baseUrl.trim().let { if (it.isEmpty() || it.endsWith("/")) it else "$it/" }
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val editor = prefs.edit().putString(KEY_BASE_URL, normalized)
        val trimmedRefresh = refreshToken?.trim().orEmpty()
        if (trimmedRefresh.isNotEmpty()) {
            editor.putString(KEY_ACCESS_TOKEN, accessToken.trim())
            editor.putString(KEY_REFRESH_TOKEN, trimmedRefresh)
        } else if (prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().isBlank()) {
            // Preserve an existing companion session when Flutter sends only a fallback access token.
            editor.putString(KEY_ACCESS_TOKEN, accessToken.trim())
        }
        editor.commit()
    }

    fun clearAuthContext(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val baseUrl = prefs.getString(KEY_BASE_URL, "").orEmpty().trim()
        val oldRefresh = prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().trim()
        prefs.edit()
            .remove(KEY_ACCESS_TOKEN)
            .remove(KEY_REFRESH_TOKEN)
            .commit()
        if (baseUrl.isNotEmpty() && oldRefresh.isNotEmpty()) {
            Thread {
                revokeCompanionRefreshToken(baseUrl, oldRefresh)
            }.start()
        }
    }

    fun pendingInboxFiles(context: Context): List<File> =
        inboxDir(context).listFiles().orEmpty()
            .filter { it.isFile && isValidChunkName(it.name) && it.length() > 0L }
            .sortedBy { it.name }

    enum class UploadOutcome { ACCEPTED, REJECTED, RETRY_LATER }

    fun drainInbox(context: Context): Int = synchronized(uploadLock) {
        val appContext = context.applicationContext
        var uploaded = 0
        for (file in pendingInboxFiles(appContext)) {
            if (!file.exists() || file.length() <= 0L) continue
            when (uploadToServer(appContext, file)) {
                UploadOutcome.ACCEPTED -> {
                    file.delete()
                    uploaded++
                    emitEvent(
                        mapOf(
                            "type" to "chunkUploaded",
                            "filename" to file.name,
                            "pendingInboxCount" to pendingInboxFiles(appContext).size,
                        ),
                    )
                }
                UploadOutcome.REJECTED -> {
                    file.delete()
                    Log.w(TAG, "Dropped permanently rejected chunk ${file.name} from phone inbox")
                    emitEvent(
                        mapOf(
                            "type" to "chunkUploaded",
                            "filename" to file.name,
                            "pendingInboxCount" to pendingInboxFiles(appContext).size,
                        ),
                    )
                }
                UploadOutcome.RETRY_LATER -> {
                    Log.w(TAG, "Deferred upload for ${file.name}; keeping in phone inbox")
                    break
                }
            }
        }
        uploaded
    }

    private fun uploadToServer(context: Context, file: File): UploadOutcome {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val baseUrl = prefs.getString(KEY_BASE_URL, "").orEmpty().trim()
        var token = prefs.getString(KEY_ACCESS_TOKEN, "").orEmpty().trim()
        val refreshToken = prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().trim()
        if (baseUrl.isEmpty() || (token.isEmpty() && refreshToken.isEmpty())) {
            Log.w(TAG, "No auth credentials synced yet; deferring ${file.name}")
            emitEvent(
                mapOf(
                    "type" to "authNeeded",
                    "pendingInboxCount" to pendingInboxFiles(context).size,
                ),
            )
            return UploadOutcome.RETRY_LATER
        }

        var refreshedThisCall = false
        if (token.isEmpty() && refreshToken.isNotEmpty()) {
            when (val r = refreshCompanionToken(context, baseUrl, refreshToken)) {
                is RefreshResult.Refreshed -> {
                    token = r.accessToken
                    refreshedThisCall = true
                }
                RefreshResult.Terminal -> {
                    clearStoredCompanionCredentials(context)
                    emitEvent(
                        mapOf(
                            "type" to "authNeeded",
                            "pendingInboxCount" to pendingInboxFiles(context).size,
                        ),
                    )
                    return UploadOutcome.RETRY_LATER
                }
                RefreshResult.Transient -> return UploadOutcome.RETRY_LATER
            }
        }

        var res = postChunk(baseUrl, token, file)
        if (res.code == 401) {
            val currentRefresh = prefs.getString(KEY_REFRESH_TOKEN, "").orEmpty().trim()
            if (!refreshedThisCall && currentRefresh.isNotEmpty()) {
                when (val r = refreshCompanionToken(context, baseUrl, currentRefresh)) {
                    is RefreshResult.Refreshed -> {
                        res = postChunk(baseUrl, r.accessToken, file)
                    }
                    RefreshResult.Terminal -> {
                        clearStoredCompanionCredentials(context)
                        emitEvent(
                            mapOf(
                                "type" to "authNeeded",
                                "pendingInboxCount" to pendingInboxFiles(context).size,
                            ),
                        )
                        return UploadOutcome.RETRY_LATER
                    }
                    RefreshResult.Transient -> return UploadOutcome.RETRY_LATER
                }
            }
            if (res.code == 401) {
                emitEvent(
                    mapOf(
                        "type" to "authNeeded",
                        "pendingInboxCount" to pendingInboxFiles(context).size,
                    ),
                )
                return UploadOutcome.RETRY_LATER
            }
        }

        if (res.code == 409 && res.bodySnippet.contains("sync_content_in_progress", ignoreCase = true)) {
            Log.i(TAG, "POST v2/sync-local-files ${file.name} already processing on server (409); treating as accepted")
            return UploadOutcome.ACCEPTED
        }

        return when (res.code) {
            in 200..299 -> UploadOutcome.ACCEPTED
            400, 413, 415, 422 -> UploadOutcome.REJECTED
            else -> UploadOutcome.RETRY_LATER
        }
    }

    private fun clearStoredCompanionCredentials(context: Context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_ACCESS_TOKEN)
            .remove(KEY_REFRESH_TOKEN)
            .commit()
    }

    private fun refreshCompanionToken(context: Context, baseUrl: String, refreshToken: String): RefreshResult {
        val payload = JSONObject().put("refresh_token", refreshToken).toString()
        val req = Request.Builder()
            .url("${baseUrl}v1/auth/refresh")
            .header("Content-Type", "application/json")
            .post(payload.toRequestBody(JSON_MEDIA_TYPE))
            .build()
        return try {
            httpClient.newCall(req).execute().use { resp ->
                val bodyText = resp.body?.string().orEmpty()
                when {
                    resp.isSuccessful -> {
                        val json = JSONObject(bodyText)
                        val newAccess = json.optString("access_token", "").ifBlank {
                            json.optString("id_token", "")
                        }.trim()
                        val newRefresh = json.optString("refresh_token", "").trim()
                        if (newAccess.isEmpty() || newRefresh.isEmpty()) {
                            Log.w(TAG, "POST v1/auth/refresh returned incomplete token bundle")
                            RefreshResult.Transient
                        } else {
                            // Synchronous commit prevents losing a rotated single-use refresh token on process kill.
                            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                                .edit()
                                .putString(KEY_ACCESS_TOKEN, newAccess)
                                .putString(KEY_REFRESH_TOKEN, newRefresh)
                                .commit()
                            Log.i(TAG, "Refreshed companion session token in background")
                            RefreshResult.Refreshed(newAccess)
                        }
                    }
                    resp.code == 401 || resp.code == 403 -> {
                        Log.w(TAG, "POST v1/auth/refresh rejected (HTTP ${resp.code}); clearing companion session")
                        RefreshResult.Terminal
                    }
                    else -> {
                        Log.w(TAG, "POST v1/auth/refresh transient failure (HTTP ${resp.code})")
                        RefreshResult.Transient
                    }
                }
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Companion token refresh exception: ${t.message}")
            RefreshResult.Transient
        }
    }

    private fun revokeCompanionRefreshToken(baseUrl: String, refreshToken: String) {
        val payload = JSONObject().put("refresh_token", refreshToken).toString()
        val req = Request.Builder()
            .url("${baseUrl}v1/auth/logout")
            .header("Content-Type", "application/json")
            .post(payload.toRequestBody(JSON_MEDIA_TYPE))
            .build()
        try {
            httpClient.newCall(req).execute().use { }
        } catch (t: Throwable) {
            Log.d(TAG, "Best-effort companion logout ignored: ${t.message}")
        }
    }

    private fun postChunk(baseUrl: String, token: String, file: File): PostResult {
        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("files", file.name, file.asRequestBody(OCTET_STREAM))
            .build()
        val req = Request.Builder()
            .url("${baseUrl}v2/sync-local-files")
            .header("Authorization", "Bearer $token")
            .header("X-App-Platform", "android")
            .header("X-Omi-Device-Model", "WearOS")
            .post(body)
            .build()
        return try {
            httpClient.newCall(req).execute().use { resp ->
                if (resp.isSuccessful) {
                    Log.i(TAG, "POST v2/sync-local-files ${file.name} -> HTTP ${resp.code}")
                    PostResult(resp.code)
                } else {
                    val snippet = resp.body?.string().orEmpty().take(240)
                    Log.w(TAG, "POST v2/sync-local-files ${file.name} -> HTTP ${resp.code}: $snippet")
                    PostResult(resp.code, snippet)
                }
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Upload exception for ${file.name}: ${t.message}")
            PostResult(-1, t.message.orEmpty())
        }
    }

    fun sendAck(context: Context, nodeId: String, filename: String, accepted: Boolean) {
        val path = (if (accepted) PATH_AUDIO_ACK_PREFIX else PATH_AUDIO_REJECT_PREFIX) + filename
        Wearable.getMessageClient(context)
            .sendMessage(nodeId, path, ByteArray(0))
            .addOnFailureListener { e ->
                Log.w(TAG, "Failed sending $path to $nodeId: ${e.message}")
            }
    }
}
