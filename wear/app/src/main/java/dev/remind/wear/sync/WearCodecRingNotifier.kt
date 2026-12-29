package dev.remind.wear.sync

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import androidx.core.app.NotificationCompat
import dev.remind.wear.R
import dev.remind.wear.ui.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

object WearCodecRingNotifier {
    private const val TAG = "RemindCodecRing"
    private const val CHANNEL_ID = "remind_codec_call_v2"
    private const val MISSED_CHANNEL_ID = "remind_codec_missed_v1"
    private const val NOTIFICATION_ID_RING = 4202
    private const val NOTIFICATION_ID_MISSED = 4203
    private const val RING_DURATION_MS = 22_000L
    private const val RING_INTERVAL_MS = 2_200L
    private val CODEC_RING_PATTERN_MS = longArrayOf(0L, 140L, 90L, 140L, 200L, 180L)

    private val ringScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val ringLock = Any()
    @Volatile
    private var activeRingJob: Job? = null

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Agent Codec Calls",
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                description = "Incoming agent voice callbacks and urgent approval rings"
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                enableVibration(true)
                vibrationPattern = CODEC_RING_PATTERN_MS
                // Ring loop drives controlled Codec chime + vibration so answering stops immediately.
                setSound(null, null)
            }
            nm.createNotificationChannel(channel)
        }
        if (nm.getNotificationChannel(MISSED_CHANNEL_ID) == null) {
            val missed = NotificationChannel(
                MISSED_CHANNEL_ID,
                "Missed Agent Callbacks",
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply {
                description = "Missed voice callbacks whose reply is waiting in chat"
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                enableVibration(false)
                setSound(null, null)
            }
            nm.createNotificationChannel(missed)
        }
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

    private fun cancelVibration(context: Context) {
        try {
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                context.getSystemService(VibratorManager::class.java)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            }
            vibrator?.cancel()
        } catch (_: Throwable) {
        }
    }

    private suspend fun playRingChimeOnce(context: Context) {
        val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
        if (audioManager != null && audioManager.ringerMode != AudioManager.RINGER_MODE_NORMAL) {
            return
        }
        val tone = try {
            ToneGenerator(AudioManager.STREAM_RING, 80)
        } catch (t: Throwable) {
            Log.w(TAG, "Codec ring chime init failed: ${t.message}")
            return
        }
        try {
            tone.startTone(ToneGenerator.TONE_PROP_BEEP2, 320)
            delay(360L)
        } finally {
            try {
                tone.stopTone()
            } catch (_: Throwable) {
            }
            tone.release()
        }
    }

    fun notifyRing(context: Context, ring: CodecRingAlert) {
        val appContext = context.applicationContext
        ensureChannel(appContext)
        stopRinging(appContext)

        val nm = appContext.getSystemService(NotificationManager::class.java)
        val canFullScreen = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            nm?.canUseFullScreenIntent() ?: false
        } else {
            true
        }
        Log.i(
            TAG,
            "Posting incoming ring id=${ring.id} reason=${ring.reason} canFullScreen=$canFullScreen",
        )

        val intent = buildOpenCodecIntent(appContext, ring)
        val pi = PendingIntent.getActivity(
            appContext,
            ring.id.hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val titlePrefix = when (ring.reason) {
            "approval_pending" -> "APPROVAL · "
            "callback_ready" -> "CALL · "
            else -> "CODEC · "
        }
        val isCallLike = ring.isCallbackReady || ring.priority == "urgent" || ring.reason == "approval_pending"
        val notification = NotificationCompat.Builder(appContext, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_remind_ongoing)
            .setContentTitle("$titlePrefix${ring.agentName}")
            .setContentText(ring.title)
            .setStyle(NotificationCompat.BigTextStyle().bigText("${ring.title}\n${ring.message}"))
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOngoing(isCallLike)
            .setAutoCancel(true)
            .setTimeoutAfter(RING_DURATION_MS)
            .setContentIntent(pi)
            .setFullScreenIntent(pi, true)
            .addAction(0, if (ring.isCallbackReady) "Answer" else "Open", pi)
            .build()

        try {
            nm?.cancel(NOTIFICATION_ID_MISSED)
            nm?.notify(NOTIFICATION_ID_RING, notification)
        } catch (t: Throwable) {
            Log.w(TAG, "Posting Codec ring notification failed: ${t.message}")
        }

        startRingLoop(appContext, ring, isCallLike)
    }

    private fun startRingLoop(context: Context, ring: CodecRingAlert, isCallLike: Boolean) {
        synchronized(ringLock) {
            activeRingJob?.cancel()
            activeRingJob = ringScope.launch {
                val deadlineMs = System.currentTimeMillis() + RING_DURATION_MS
                val maxPulses = if (isCallLike) 10 else 2
                var pulse = 0
                while (isActive && pulse < maxPulses && System.currentTimeMillis() < deadlineMs) {
                    if (WearCodecStore.state.value.activeRing?.id != ring.id) {
                        break
                    }
                    buzzWrist(context, urgent = isCallLike)
                    if (isCallLike) {
                        playRingChimeOnce(context)
                    }
                    pulse++
                    if (pulse < maxPulses) {
                        delay(RING_INTERVAL_MS)
                    }
                }
                val stillUnanswered = isActive && WearCodecStore.state.value.activeRing?.id == ring.id
                if (stillUnanswered && isCallLike) {
                    Log.i(TAG, "Ring id=${ring.id} timed out unanswered; falling back to missed notification")
                    postMissedCallbackNotification(context, ring)
                }
            }
        }
    }

    private fun postMissedCallbackNotification(context: Context, ring: CodecRingAlert) {
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        nm.cancel(NOTIFICATION_ID_RING)
        val pi = PendingIntent.getActivity(
            context,
            ("missed_" + ring.id).hashCode(),
            buildOpenCodecIntent(context, ring),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val missed = NotificationCompat.Builder(context, MISSED_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_remind_ongoing)
            .setContentTitle("Missed call · ${ring.agentName}")
            .setContentText(ring.message)
            .setStyle(NotificationCompat.BigTextStyle().bigText(ring.message))
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setCategory(NotificationCompat.CATEGORY_MISSED_CALL)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()
        try {
            nm.notify(NOTIFICATION_ID_MISSED, missed)
        } catch (_: Throwable) {
        }
    }

    private fun buildOpenCodecIntent(context: Context, ring: CodecRingAlert): Intent =
        Intent(context, MainActivity::class.java).apply {
            addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP,
            )
            putExtra(MainActivity.EXTRA_OPEN_CODEC, true)
            if (ring.agentId.isNotEmpty()) putExtra(MainActivity.EXTRA_AGENT_ID, ring.agentId)
            if (!ring.approvalId.isNullOrBlank()) putExtra(MainActivity.EXTRA_APPROVAL_ID, ring.approvalId)
            putExtra(MainActivity.EXTRA_RING_ID, ring.id)
        }

    fun stopRinging(context: Context) {
        synchronized(ringLock) {
            activeRingJob?.cancel()
            activeRingJob = null
        }
        cancelVibration(context.applicationContext)
    }

    fun cancelRingNotification(context: Context) {
        val appContext = context.applicationContext
        stopRinging(appContext)
        try {
            val nm = appContext.getSystemService(NotificationManager::class.java)
            nm?.cancel(NOTIFICATION_ID_RING)
            nm?.cancel(NOTIFICATION_ID_MISSED)
        } catch (_: Throwable) {
        }
    }
}
