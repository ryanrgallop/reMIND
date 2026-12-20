package dev.remind.wear.sync

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import dev.remind.wear.WearStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class PowerConnectionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                WearStore.refreshBattery(context)
                WearSyncManager.broadcastState(context)
                if (intent.action == Intent.ACTION_POWER_CONNECTED) {
                    WearSyncManager.drainIfAllowed(context)
                }
            } finally {
                pending.finish()
            }
        }
    }
}
