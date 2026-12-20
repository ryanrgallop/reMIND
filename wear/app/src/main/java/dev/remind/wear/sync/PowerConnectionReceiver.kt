package dev.remind.wear.sync

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import dev.remind.wear.WearStore

class PowerConnectionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val appContext = context.applicationContext
        WearStore.refreshBattery(appContext)
        WearSyncManager.launchBroadcastState(appContext)
        if (intent.action == Intent.ACTION_POWER_CONNECTED) {
            WearSyncManager.launchDrain(appContext)
        }
    }
}
