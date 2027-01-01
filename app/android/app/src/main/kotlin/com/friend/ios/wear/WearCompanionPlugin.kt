package com.friend.ios.wear

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.google.android.gms.wearable.PutDataMapRequest
import com.google.android.gms.wearable.Wearable
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import org.json.JSONObject

class WearCompanionPlugin private constructor(
    private val context: Context,
    private val onEndLockscreenCall: (() -> Unit)? = null,
    private val onSetVoiceKeepScreenOn: ((Boolean) -> Unit)? = null,
) : MethodChannel.MethodCallHandler, EventChannel.StreamHandler {

    private val mainHandler = Handler(Looper.getMainLooper())
    @Volatile
    private var eventSink: EventChannel.EventSink? = null

    override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
        eventSink = events
        WearBridgeStore.setEventListener { payload ->
            mainHandler.post { eventSink?.success(payload) }
        }
    }

    override fun onCancel(arguments: Any?) {
        eventSink = null
        WearBridgeStore.setEventListener(null)
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "getStatus" -> getStatus(result)
            "startWatchRecording" -> sendCommandToWatch(WearBridgeStore.PATH_CMD_START, ByteArray(0), result)
            "stopWatchRecording" -> sendCommandToWatch(WearBridgeStore.PATH_CMD_STOP, ByteArray(0), result)
            "syncWatchNow" -> {
                sendCommandToWatch(WearBridgeStore.PATH_CMD_SYNC, ByteArray(0), result)
                if (WearBridgeStore.pendingInboxFiles(context).isNotEmpty()) {
                    WearInboxUploadWorker.enqueueImmediate(context)
                }
            }
            "setWatchConfig" -> {
                val uploadOnly = call.argument<Boolean>("uploadOnlyOnCharger")
                val vadEnabled = call.argument<Boolean>("vadEnabled")
                val updatedAtMs = System.currentTimeMillis()
                val req = PutDataMapRequest.create(WearBridgeStore.PATH_CONFIG_DATA).apply {
                    uploadOnly?.let { dataMap.putBoolean("uploadOnlyOnCharger", it) }
                    vadEnabled?.let { dataMap.putBoolean("vadEnabled", it) }
                    dataMap.putLong("updatedAtMs", updatedAtMs)
                }.asPutDataRequest().setUrgent()
                Wearable.getDataClient(context).putDataItem(req)
                    .addOnFailureListener { e ->
                        Log.w(TAG, "DataClient putDataItem failed for config: ${e.message}")
                    }

                val json = JSONObject().put("updatedAtMs", updatedAtMs)
                uploadOnly?.let { json.put("uploadOnlyOnCharger", it) }
                vadEnabled?.let { json.put("vadEnabled", it) }
                sendCommandToWatch(
                    WearBridgeStore.PATH_CMD_CONFIG,
                    json.toString().toByteArray(Charsets.UTF_8),
                    result,
                )
            }
            "hasCompanionRefreshToken" -> {
                result.success(WearBridgeStore.hasRefreshToken(context))
            }
            "syncAuthContext" -> {
                val baseUrl = call.argument<String>("baseUrl").orEmpty()
                val accessToken = call.argument<String>("accessToken").orEmpty()
                val refreshToken = call.argument<String>("refreshToken")
                WearBridgeStore.saveAuthContext(context, baseUrl, accessToken, refreshToken)
                if (WearBridgeStore.pendingInboxFiles(context).isNotEmpty()) {
                    WearInboxUploadWorker.enqueueImmediate(context)
                }
                pingConnectedWatch()
                WearCodecBridge.enqueueAgentSync(context)
                ProactiveRingListenerService.ensureRunning(context)
                result.success(true)
            }
            "syncCodecAgents" -> {
                WearCodecBridge.enqueueAgentSync(context)
                ProactiveRingListenerService.ensureRunning(context)
                result.success(true)
            }
            "consumePendingIncomingRing" -> {
                result.success(takePendingIncomingRingJson())
            }
            "endLockscreenCall" -> {
                onEndLockscreenCall?.invoke()
                result.success(true)
            }
            "setVoiceKeepScreenOn" -> {
                val enabled = call.argument<Boolean>("enabled") == true
                onSetVoiceKeepScreenOn?.invoke(enabled)
                result.success(enabled)
            }
            "getBackgroundCallsEnabled" -> {
                result.success(WearBridgeStore.isBackgroundCallsEnabled(context))
            }
            "setBackgroundCallsEnabled" -> {
                val enabled = call.argument<Boolean>("enabled") ?: true
                WearBridgeStore.setBackgroundCallsEnabled(context, enabled)
                if (enabled) {
                    ProactiveRingListenerService.ensureRunning(context)
                } else {
                    ProactiveRingListenerService.stop(context)
                }
                result.success(enabled)
            }
            "clearAuthContext" -> {
                WearBridgeStore.clearAuthContext(context)
                ProactiveRingListenerService.stop(context)
                result.success(true)
            }
            else -> result.notImplemented()
        }
    }

    private fun pingConnectedWatch() {
        Wearable.getNodeClient(context).connectedNodes
            .addOnSuccessListener { nodes ->
                val watch = nodes.firstOrNull { it.isNearby } ?: nodes.firstOrNull()
                if (watch != null) {
                    Wearable.getMessageClient(context)
                        .sendMessage(watch.id, WearBridgeStore.PATH_CMD_PING, ByteArray(0))
                }
            }
    }

    private fun getStatus(result: MethodChannel.Result) {
        Wearable.getNodeClient(context).connectedNodes
            .addOnSuccessListener { nodes ->
                val watch = nodes.firstOrNull { it.isNearby } ?: nodes.firstOrNull()
                if (watch != null) {
                    Wearable.getMessageClient(context)
                        .sendMessage(watch.id, WearBridgeStore.PATH_CMD_PING, ByteArray(0))
                }
                result.success(
                    mapOf(
                        "connected" to (watch != null),
                        "nodeId" to (watch?.id ?: WearBridgeStore.lastNodeId(context).orEmpty()),
                        "nodeName" to (watch?.displayName ?: WearBridgeStore.lastNodeName(context).orEmpty()),
                        "stateJson" to WearBridgeStore.lastStateJson(context),
                        "pendingInboxCount" to WearBridgeStore.pendingInboxFiles(context).size,
                        "hasRefreshToken" to WearBridgeStore.hasRefreshToken(context),
                        "backgroundCallsEnabled" to WearBridgeStore.isBackgroundCallsEnabled(context),
                    ),
                )
            }
            .addOnFailureListener { e ->
                Log.w(TAG, "Wear node lookup unavailable: ${e.message}")
                result.success(
                    mapOf(
                        "connected" to false,
                        "nodeId" to "",
                        "nodeName" to "",
                        "stateJson" to WearBridgeStore.lastStateJson(context),
                        "pendingInboxCount" to WearBridgeStore.pendingInboxFiles(context).size,
                        "hasRefreshToken" to WearBridgeStore.hasRefreshToken(context),
                        "backgroundCallsEnabled" to WearBridgeStore.isBackgroundCallsEnabled(context),
                    ),
                )
            }
    }

    private fun sendCommandToWatch(path: String, payload: ByteArray, result: MethodChannel.Result) {
        Wearable.getNodeClient(context).connectedNodes
            .addOnSuccessListener { nodes ->
                val watch = nodes.firstOrNull { it.isNearby } ?: nodes.firstOrNull()
                if (watch == null) {
                    result.success(false)
                    return@addOnSuccessListener
                }
                Wearable.getMessageClient(context)
                    .sendMessage(watch.id, path, payload)
                    .addOnSuccessListener { result.success(true) }
                    .addOnFailureListener { e ->
                        Log.w(TAG, "Failed sending $path to watch: ${e.message}")
                        result.success(false)
                    }
            }
            .addOnFailureListener { e ->
                Log.w(TAG, "Node lookup failed for $path: ${e.message}")
                result.success(false)
            }
    }

    companion object {
        private const val TAG = "RemindWearPlugin"
        private const val METHOD_CHANNEL = "com.omi/wear_companion"
        private const val EVENT_CHANNEL = "com.omi/wear_companion/events"

        @Volatile
        private var pendingIncomingRingJson: String? = null

        fun deliverIncomingRing(ringJson: String, lockscreenCall: Boolean = false) {
            val trimmed = ringJson.trim()
            if (trimmed.isEmpty()) return
            val payload = if (lockscreenCall) {
                runCatching { JSONObject(trimmed).put("_lockscreen_call", true).toString() }.getOrDefault(trimmed)
            } else {
                trimmed
            }
            pendingIncomingRingJson = payload
            Log.i(TAG, "Staging incoming ring for Flutter delivery (lockscreenCall=$lockscreenCall)")
            WearBridgeStore.emitEvent(
                mapOf(
                    "type" to "incoming_ring",
                    "ringJson" to payload,
                ),
            )
        }

        fun takePendingIncomingRingJson(): String? {
            val current = pendingIncomingRingJson
            pendingIncomingRingJson = null
            return current
        }

        fun register(
            flutterEngine: FlutterEngine,
            context: Context,
            onEndLockscreenCall: (() -> Unit)? = null,
            onSetVoiceKeepScreenOn: ((Boolean) -> Unit)? = null,
        ): WearCompanionPlugin {
            val plugin = WearCompanionPlugin(context.applicationContext, onEndLockscreenCall, onSetVoiceKeepScreenOn)
            val messenger = flutterEngine.dartExecutor.binaryMessenger
            MethodChannel(messenger, METHOD_CHANNEL).setMethodCallHandler(plugin)
            EventChannel(messenger, EVENT_CHANNEL).setStreamHandler(plugin)
            return plugin
        }
    }
}
