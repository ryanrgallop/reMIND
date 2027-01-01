package com.friend.ios.wear

import android.net.Uri
import android.util.Log
import com.google.android.gms.wearable.ChannelClient
import com.google.android.gms.wearable.DataEvent
import com.google.android.gms.wearable.DataEventBuffer
import com.google.android.gms.wearable.DataMapItem
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.Wearable
import com.google.android.gms.wearable.WearableListenerService
import java.io.File

class WearAudioSyncService : WearableListenerService() {
    override fun onDataChanged(dataEvents: DataEventBuffer) {
        try {
            for (event in dataEvents) {
                if (event.type != DataEvent.TYPE_CHANGED) continue
                val path = event.dataItem.uri.path ?: continue
                if (path == WearBridgeStore.PATH_CONFIG_DATA) {
                    val dataMap = DataMapItem.fromDataItem(event.dataItem).dataMap
                    val payload = mutableMapOf<String, Any?>("type" to "config")
                    if (dataMap.containsKey("uploadOnlyOnCharger")) {
                        payload["uploadOnlyOnCharger"] = dataMap.getBoolean("uploadOnlyOnCharger")
                    }
                    if (dataMap.containsKey("vadEnabled")) {
                        payload["vadEnabled"] = dataMap.getBoolean("vadEnabled")
                    }
                    WearBridgeStore.emitEvent(payload)
                }
            }
        } finally {
            dataEvents.release()
        }
    }

    override fun onMessageReceived(event: MessageEvent) {
        when (event.path) {
            WearBridgeStore.PATH_STATE -> {
                val json = String(event.data, Charsets.UTF_8)
                WearBridgeStore.saveWatchState(applicationContext, event.sourceNodeId, json)
                WearCodecBridge.enqueueWatchInboxSync(applicationContext, throttled = true)
            }
            WearBridgeStore.PATH_CODEC_SYNC_REQUEST -> {
                WearCodecBridge.enqueueAgentSync(applicationContext)
            }
            WearBridgeStore.PATH_CODEC_TURN_CANCEL -> {
                WearCodecBridge.cancelTurnFromJson(String(event.data, Charsets.UTF_8))
            }
            WearBridgeStore.PATH_CODEC_TURN_DETACH -> {
                WearCodecBridge.detachTurnFromJson(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
            WearBridgeStore.PATH_CODEC_WARM -> {
                WearCodecBridge.handleWatchWarm(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
            WearBridgeStore.PATH_CODEC_APPROVAL_DECISION -> {
                WearCodecBridge.handleWatchApprovalDecision(
                    applicationContext,
                    event.sourceNodeId,
                    String(event.data, Charsets.UTF_8),
                )
            }
            WearBridgeStore.PATH_CODEC_RING_ACK -> {
                WearCodecBridge.handleWatchRingAck(
                    applicationContext,
                    String(event.data, Charsets.UTF_8),
                )
            }
            WearBridgeStore.PATH_CODEC_RING_ANSWER -> {
                WearCodecBridge.handleWatchRingAnswer(
                    applicationContext,
                    event.sourceNodeId,
                    String(event.data, Charsets.UTF_8),
                )
            }
        }
    }

    override fun onChannelOpened(channel: ChannelClient.Channel) {
        val path = channel.path
        if (WearCodecBridge.onChannelOpened(applicationContext, channel)) {
            return
        }
        if (!path.startsWith(WearBridgeStore.PATH_AUDIO_CHUNK_PREFIX)) {
            return
        }
        val filename = path.removePrefix(WearBridgeStore.PATH_AUDIO_CHUNK_PREFIX)
        val appContext = applicationContext
        val channelClient = Wearable.getChannelClient(appContext)
        if (!WearBridgeStore.isValidChunkName(filename)) {
            Log.w(TAG, "Ignoring invalid watch chunk filename: $filename")
            channelClient.close(channel)
            return
        }

        WearBridgeStore.sweepStaleStaging(appContext)
        val partFile = File(WearBridgeStore.stagingDir(appContext), "${filename}.${System.nanoTime()}.part")
        WearBridgeStore.registerPendingReceive(channel, channel.nodeId, filename, partFile)

        // Non-blocking GMS native file receive: avoids blocking a Java thread on a stalled Bluetooth pipe.
        channelClient.receiveFile(channel, Uri.fromFile(partFile), false)
            .addOnFailureListener { e ->
                Log.e(TAG, "receiveFile failed for $filename: ${e.message}")
                WearBridgeStore.takePendingReceive(channel)?.partFile?.delete()
                partFile.delete()
                channelClient.close(channel)
            }
    }

    override fun onInputClosed(channel: ChannelClient.Channel, closeReason: Int, appSpecificErrorCode: Int) {
        val appContext = applicationContext
        if (WearCodecBridge.onInputClosed(appContext, channel, closeReason)) {
            return
        }
        val pending = WearBridgeStore.takePendingReceive(channel)
        Wearable.getChannelClient(appContext).close(channel)
        if (pending == null) {
            return
        }

        val normalClose = closeReason == ChannelClient.ChannelCallback.CLOSE_REASON_NORMAL
        if (!normalClose) {
            Log.w(
                TAG,
                "Watch chunk ${pending.filename} closed abnormally (reason=$closeReason err=$appSpecificErrorCode); dropping partial file",
            )
            pending.partFile.delete()
            return
        }

        if (!pending.partFile.exists() || pending.partFile.length() <= 0L) {
            Log.w(TAG, "Watch chunk ${pending.filename} arrived empty; dropping")
            pending.partFile.delete()
            return
        }

        WearBridgeStore.commitReceivedChunk(appContext, pending.nodeId, pending.filename, pending.partFile)
    }

    override fun onChannelClosed(channel: ChannelClient.Channel, closeReason: Int, appSpecificErrorCode: Int) {
        if (WearCodecBridge.onChannelClosed(channel)) {
            return
        }
        val pending = WearBridgeStore.takePendingReceive(channel) ?: return
        Log.w(
            TAG,
            "Channel closed before input completion for ${pending.filename} (reason=$closeReason err=$appSpecificErrorCode); cleaning partial file",
        )
        pending.partFile.delete()
    }

    companion object {
        private const val TAG = "RemindWearListener"
    }
}
