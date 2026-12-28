package dev.remind.wear.sync

import android.util.Log
import com.google.android.gms.wearable.ChannelClient
import com.google.android.gms.wearable.DataEvent
import com.google.android.gms.wearable.DataEventBuffer
import com.google.android.gms.wearable.DataMapItem
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.WearableListenerService
import dev.remind.wear.WearStore
import dev.remind.wear.audio.WearRecorderService
import org.json.JSONObject

class WearCommandListenerService : WearableListenerService() {
    override fun onDataChanged(dataEvents: DataEventBuffer) {
        try {
            for (event in dataEvents) {
                if (event.type != DataEvent.TYPE_CHANGED) continue
                val path = event.dataItem.uri.path ?: continue
                if (path == WearSyncManager.PATH_CONFIG_DATA) {
                    val dataMap = DataMapItem.fromDataItem(event.dataItem).dataMap
                    val uploadOnly = if (dataMap.containsKey("uploadOnlyOnCharger")) {
                        dataMap.getBoolean("uploadOnlyOnCharger")
                    } else {
                        null
                    }
                    val vadEnabled = if (dataMap.containsKey("vadEnabled")) {
                        dataMap.getBoolean("vadEnabled")
                    } else {
                        null
                    }
                    val updatedAt = dataMap.getLong("updatedAtMs", System.currentTimeMillis())
                    if (WearStore.applyConfig(this, uploadOnly, vadEnabled, updatedAt)) {
                        Log.i(TAG, "Applied DataLayer config: uploadOnlyOnCharger=$uploadOnly vad=$vadEnabled")
                        WearSyncManager.launchBroadcastState(applicationContext)
                        WearSyncManager.launchDrain(applicationContext)
                        WearSyncManager.schedulePendingDrainWork(applicationContext)
                    }
                } else if (path == WearCodecBridge.PATH_CODEC_AGENTS_DATA ||
                    path == WearCodecBridge.PATH_CODEC_APPROVALS_DATA ||
                    path.startsWith(WearCodecBridge.PATH_CODEC_AVATAR_DATA_PREFIX)
                ) {
                    val dataMap = DataMapItem.fromDataItem(event.dataItem).dataMap
                    WearCodecBridge.launchHandleDataMap(applicationContext, path, dataMap)
                }
            }
        } finally {
            dataEvents.release()
        }
    }

    override fun onMessageReceived(event: MessageEvent) {
        val path = event.path
        Log.i(TAG, "Received message path=$path")
        when {
            path == WearSyncManager.PATH_CMD_START -> {
                try {
                    WearRecorderService.start(this)
                } catch (t: Throwable) {
                    Log.w(TAG, "Background mic FGS blocked (${t.javaClass.simpleName}): ${t.message}")
                    WearStore.update {
                        it.copy(
                            isRecording = false,
                            lastError = "Tap watch notification to start mic (Wear OS blocks background mic start)",
                        )
                    }
                    WearRecorderService.postStartPromptNotification(applicationContext)
                    WearSyncManager.launchBroadcastState(applicationContext)
                }
            }
            path == WearSyncManager.PATH_CMD_STOP -> {
                WearRecorderService.stop(this)
            }
            path == WearSyncManager.PATH_CMD_SYNC -> {
                WearSyncManager.launchDrain(applicationContext, force = true)
            }
            path == WearSyncManager.PATH_CMD_PING -> {
                WearSyncManager.launchBroadcastState(applicationContext)
                WearSyncManager.launchDrain(applicationContext, force = false)
            }
            path == WearSyncManager.PATH_CMD_CONFIG -> {
                try {
                    val json = JSONObject(String(event.data, Charsets.UTF_8))
                    val uploadOnly = if (json.has("uploadOnlyOnCharger")) json.getBoolean("uploadOnlyOnCharger") else null
                    val vadEnabled = if (json.has("vadEnabled")) json.getBoolean("vadEnabled") else null
                    val updatedAt = json.optLong("updatedAtMs", System.currentTimeMillis())
                    WearStore.applyConfig(this, uploadOnly, vadEnabled, updatedAt)
                    WearSyncManager.launchBroadcastState(applicationContext)
                    WearSyncManager.launchDrain(applicationContext)
                    WearSyncManager.schedulePendingDrainWork(applicationContext)
                } catch (t: Throwable) {
                    Log.w(TAG, "Invalid config payload: ${t.message}")
                }
            }
            path.startsWith(WearSyncManager.PATH_AUDIO_ACK_PREFIX) -> {
                val filename = path.removePrefix(WearSyncManager.PATH_AUDIO_ACK_PREFIX)
                WearSyncManager.onAckReceived(applicationContext, filename, accepted = true)
            }
            path.startsWith(WearSyncManager.PATH_AUDIO_REJECT_PREFIX) -> {
                val filename = path.removePrefix(WearSyncManager.PATH_AUDIO_REJECT_PREFIX)
                WearSyncManager.onAckReceived(applicationContext, filename, accepted = false)
            }
            path == WearCodecBridge.PATH_CODEC_TURN_EVENT -> {
                WearCodecBridge.handleIncomingTurnEvent(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
            path == WearCodecBridge.PATH_CODEC_RING -> {
                WearCodecBridge.handleIncomingRing(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
            path == WearCodecBridge.PATH_CODEC_APPROVAL_RESULT -> {
                WearCodecBridge.handleApprovalResult(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
        }
    }

    override fun onChannelOpened(channel: ChannelClient.Channel) {
        WearCodecBridge.onReplyChannelOpened(applicationContext, channel)
    }

    override fun onInputClosed(channel: ChannelClient.Channel, closeReason: Int, appSpecificErrorCode: Int) {
        WearCodecBridge.onReplyInputClosed(applicationContext, channel, closeReason)
    }

    override fun onChannelClosed(channel: ChannelClient.Channel, closeReason: Int, appSpecificErrorCode: Int) {
        WearCodecBridge.onReplyChannelClosed(channel)
    }

    companion object {
        private const val TAG = "RemindWearCmd"
    }
}
