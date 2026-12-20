package dev.remind.wear.sync

import android.content.Intent
import android.util.Log
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.WearableListenerService
import dev.remind.wear.WearStore
import dev.remind.wear.audio.WearRecorderService
import dev.remind.wear.ui.MainActivity
import org.json.JSONObject

class WearCommandListenerService : WearableListenerService() {
    override fun onMessageReceived(event: MessageEvent) {
        val path = event.path
        Log.i(TAG, "Received message path=$path")
        when {
            path == WearSyncManager.PATH_CMD_START -> {
                try {
                    WearRecorderService.start(this)
                } catch (_: Throwable) {
                    val launch = Intent(this, MainActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                        .putExtra(MainActivity.EXTRA_AUTO_START, true)
                    startActivity(launch)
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
                    if (json.has("uploadOnlyOnCharger")) {
                        WearStore.setUploadOnlyOnCharger(this, json.getBoolean("uploadOnlyOnCharger"))
                    }
                    if (json.has("vadEnabled")) {
                        WearStore.setVadEnabled(this, json.getBoolean("vadEnabled"))
                    }
                    WearSyncManager.launchBroadcastState(applicationContext)
                    WearSyncManager.launchDrain(applicationContext)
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
        }
    }

    companion object {
        private const val TAG = "RemindWearCmd"
    }
}
