package dev.remind.wear.sync

import android.content.Context
import android.util.Log
import com.google.android.gms.wearable.Node
import com.google.android.gms.wearable.Wearable
import dev.remind.wear.WearStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.tasks.await
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.io.FileInputStream
import java.util.concurrent.ConcurrentHashMap

object WearSyncManager {
    private const val TAG = "RemindWearSync"
    const val PATH_STATE = "/remind/state"
    const val PATH_AUDIO_CHUNK_PREFIX = "/remind/audio-chunk/"
    const val PATH_AUDIO_ACK_PREFIX = "/remind/audio-ack/"
    const val PATH_AUDIO_REJECT_PREFIX = "/remind/audio-reject/"
    const val PATH_CMD_START = "/remind/cmd/start"
    const val PATH_CMD_STOP = "/remind/cmd/stop"
    const val PATH_CMD_SYNC = "/remind/cmd/sync"
    const val PATH_CMD_CONFIG = "/remind/cmd/config"
    const val PATH_CMD_PING = "/remind/cmd/ping"

    private const val ACK_TIMEOUT_MS = 45_000L

    private val syncScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val drainMutex = Mutex()
    private val pendingAcks = ConcurrentHashMap<String, CompletableDeferred<AckOutcome>>()

    enum class AckOutcome { ACCEPTED, REJECTED }

    fun launchBroadcastState(context: Context) {
        val appContext = context.applicationContext
        syncScope.launch { broadcastState(appContext) }
    }

    fun launchDrain(context: Context, force: Boolean = false) {
        val appContext = context.applicationContext
        syncScope.launch { drainIfAllowed(appContext, force = force) }
    }

    fun onAckReceived(context: Context, filename: String, accepted: Boolean) {
        val appContext = context.applicationContext
        val waiter = pendingAcks.remove(filename)
        if (waiter != null) {
            waiter.complete(if (accepted) AckOutcome.ACCEPTED else AckOutcome.REJECTED)
            return
        }
        if (WearChunkQueue.deleteByName(WearChunkQueue.pendingDir(appContext), filename)) {
            if (accepted) {
                WearStore.markSynced(appContext)
                Log.i(TAG, "Chunk cleared on async ACK: $filename")
            } else {
                Log.w(TAG, "Chunk cleared on async reject: $filename")
            }
            WearChunkQueue.refreshState(appContext)
            launchBroadcastState(appContext)
        }
    }

    suspend fun refreshPhoneConnection(context: Context): Node? = withContext(Dispatchers.IO) {
        val nodes = try {
            Wearable.getNodeClient(context).connectedNodes.await()
        } catch (t: Throwable) {
            Log.w(TAG, "Node lookup failed: ${t.message}")
            emptyList()
        }
        val phone = nodes.firstOrNull { it.isNearby } ?: nodes.firstOrNull()
        WearStore.update {
            it.copy(
                phoneConnected = phone != null,
                phoneName = phone?.displayName.orEmpty(),
            )
        }
        phone
    }

    suspend fun broadcastState(context: Context) = withContext(Dispatchers.IO) {
        WearStore.refreshBattery(context)
        WearChunkQueue.refreshState(context)
        val phone = refreshPhoneConnection(context) ?: return@withContext
        val payload = WearStore.state.value.toStateJson(WearStore.deviceName).toByteArray(Charsets.UTF_8)
        try {
            Wearable.getMessageClient(context).sendMessage(phone.id, PATH_STATE, payload).await()
        } catch (t: Throwable) {
            Log.w(TAG, "State broadcast failed: ${t.message}")
        }
    }

    suspend fun drainIfAllowed(context: Context, force: Boolean = false) = withContext(Dispatchers.IO) {
        drainMutex.withLock {
            val (_, charging) = WearStore.refreshBattery(context)
            val state = WearStore.state.value
            if (!force && state.uploadOnlyOnCharger && !charging) {
                WearChunkQueue.refreshState(context)
                return@withLock
            }

            val dir = WearChunkQueue.pendingDir(context)
            val files = WearChunkQueue.waiting(dir)
            if (files.isEmpty()) {
                WearChunkQueue.refreshState(context)
                return@withLock
            }

            val phone = refreshPhoneConnection(context)
            if (phone == null) {
                WearChunkQueue.refreshState(context)
                return@withLock
            }

            WearStore.update { it.copy(isSyncing = true, lastError = null) }
            try {
                for (file in files) {
                    if (!force && WearStore.state.value.uploadOnlyOnCharger) {
                        val (_, stillCharging) = WearStore.refreshBattery(context)
                        if (!stillCharging) break
                    }
                    val ok = sendSingleChunk(context, phone.id, file)
                    if (!ok) break
                    WearChunkQueue.refreshState(context)
                }
            } finally {
                WearStore.update { it.copy(isSyncing = false) }
                WearChunkQueue.refreshState(context)
                broadcastState(context)
            }
        }
    }

    private suspend fun sendSingleChunk(context: Context, nodeId: String, file: File): Boolean {
        val ack = CompletableDeferred<AckOutcome>()
        pendingAcks[file.name] = ack
        val channelClient = Wearable.getChannelClient(context)
        val channel = try {
            channelClient.openChannel(nodeId, "$PATH_AUDIO_CHUNK_PREFIX${file.name}").await()
        } catch (t: Throwable) {
            pendingAcks.remove(file.name)
            Log.w(TAG, "openChannel failed for ${file.name}: ${t.message}")
            return false
        }

        try {
            val outputStream = channelClient.getOutputStream(channel).await()
            outputStream.use { out ->
                FileInputStream(file).use { input ->
                    val buffer = ByteArray(16 * 1024)
                    while (true) {
                        val read = input.read(buffer)
                        if (read <= 0) break
                        out.write(buffer, 0, read)
                    }
                    out.flush()
                }
            }
        } catch (t: Throwable) {
            pendingAcks.remove(file.name)
            Log.w(TAG, "Channel stream failed for ${file.name}: ${t.message}")
            try {
                channelClient.close(channel).await()
            } catch (_: Throwable) {
            }
            return false
        }

        try {
            channelClient.close(channel).await()
        } catch (_: Throwable) {
        }

        val outcome = withTimeoutOrNull(ACK_TIMEOUT_MS) { ack.await() }
        pendingAcks.remove(file.name)

        return when (outcome) {
            AckOutcome.ACCEPTED -> {
                file.delete()
                WearStore.markSynced(context)
                Log.i(TAG, "Chunk synced and acknowledged: ${file.name}")
                true
            }
            AckOutcome.REJECTED -> {
                file.delete()
                Log.w(TAG, "Chunk permanently rejected by phone/server, dropped: ${file.name}")
                true
            }
            null -> {
                Log.w(TAG, "Timed out waiting for phone ACK on ${file.name}; keeping in queue")
                false
            }
        }
    }
}
