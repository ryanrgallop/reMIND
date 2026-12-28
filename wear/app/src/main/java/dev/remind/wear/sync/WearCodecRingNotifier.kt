package dev.remind.wear.sync

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import androidx.core.app.NotificationCompat
import dev.remind.wear.R
import dev.remind.wear.ui.MainActivity

object WearCodecRingNotifier {
    private const val TAG = "RemindCodecRing"
    private const val CHANNEL_ID = "remind_codec_ring"
    private const val NOTIFICATION_ID_RING = 4202
    private val CODEC_RING_PATTERN_MS = longArrayOf(0L, 140L, 90L, 140L, 200L, 180L)

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Agent Codec Ring",
            NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            description = "Proactive agent alerts and wrist approval confirmations"
            enableVibration(true)
            vibrationPattern = CODEC_RING_PATTERN_MS
        }
        nm.createNotificationChannel(channel)
    }

    fun buzzWrist(context: Context, urgent: Boolean = false) {
        try {
            val pattern = if (urgent) CODEC_RING_PATTERN_MS else longArrayOf(0L, 120L, 90L, 120L)
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                context.getSystemService(VibratorManager::class.java)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            } ?: return

            if (!vibrator.hasVibrator()) return
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vibrator.vibrate(VibrationEffect.createWaveform(pattern, -1))
            } else {
                @Suppress("DEPRECATION")
                vibrator.vibrate(pattern, -1)
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Watch vibration failed: ${t.message}")
        }
    }

    fun notifyRing(context: Context, ring: CodecRingAlert) {
        val appContext = context.applicationContext
        ensureChannel(appContext)
        buzzWrist(appContext, urgent = ring.priority == "urgent" || ring.reason == "approval_pending")

        val intent = Intent(appContext, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            putExtra(MainActivity.EXTRA_OPEN_CODEC, true)
            if (ring.agentId.isNotEmpty()) putExtra(MainActivity.EXTRA_AGENT_ID, ring.agentId)
            if (!ring.approvalId.isNullOrBlank()) putExtra(MainActivity.EXTRA_APPROVAL_ID, ring.approvalId)
            putExtra(MainActivity.EXTRA_RING_ID, ring.id)
        }
        val pi = PendingIntent.getActivity(
            appContext,
            ring.id.hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val titlePrefix = if (ring.reason == "approval_pending") "APPROVAL · " else "CODEC · "
        val notification = NotificationCompat.Builder(appContext, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_remind_ongoing)
            .setContentTitle("$titlePrefix${ring.agentName}")
            .setContentText(ring.title)
            .setStyle(NotificationCompat.BigTextStyle().bigText("${ring.title}\n${ring.message}"))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()

        try {
            appContext.getSystemService(NotificationManager::class.java)
                ?.notify(NOTIFICATION_ID_RING, notification)
        } catch (t: Throwable) {
            Log.w(TAG, "Posting Codec ring notification failed: ${t.message}")
        }
    }

    fun cancelRingNotification(context: Context) {
        try {
            context.applicationContext
                .getSystemService(NotificationManager::class.java)
                ?.cancel(NOTIFICATION_ID_RING)
        } catch (_: Throwable) {
        }
    }
}
