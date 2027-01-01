package com.friend.ios.wear

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Handles background notification actions (e.g. Later / Dismiss) for incoming phone agent calls.
 */
class PhoneCallActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != ACTION_DISMISS_RING) return
        val ringId = intent.getStringExtra(WearCodecBridge.EXTRA_INCOMING_RING_ID)?.trim().orEmpty()
        if (ringId.isEmpty()) return

        WearCodecBridge.cancelIncomingPhoneRingNotification(context, ringId)
        val pending = goAsync()
        WearCodecBridge.dismissRingFromPhone(context.applicationContext, ringId) {
            pending.finish()
        }
    }

    companion object {
        const val ACTION_DISMISS_RING = "com.friend.ios.wear.action.DISMISS_AGENT_RING"
    }
}
