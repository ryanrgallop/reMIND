package dev.remind.wear.sync

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.RingtoneManager
import android.media.ToneGenerator
import android.os.Build
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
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
    private const val CHANNEL_ID = "remind_codec_call_v3"
    private const val MISSED_CHANNEL_ID = "remind_codec_missed_v2"
    private const val NOTIFICATION_ID_RING = 4210
    private const val NOTIFICATION_ID_MISSED = 4211
    private const val RING_DURATION_MS = 22_000L
    private const val RING_INTERVAL_MS = 2_200L
    private val CODEC_RING_PATTERN_MS = longArrayOf(0L, 180L, 90L, 180L, 200L, 220L)

    private val ringScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val ringLock = Any()
    @Volatile
    private var activeRingJob: Job? = null
    @Volatile
    private var activeLoopWakeLock: PowerManager.WakeLock? = null

    fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val ringtoneUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
            val audioAttrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build()
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Agent Codec Calls",
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                description = "Incoming agent voice callbacks and urgent approval rings"
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                enableVibration(true)
                vibrationPattern = CODEC_RING_PATTERN_MS
                setSound(ringtoneUri, audioAttrs)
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
            val dndMode = try {
                Settings.Global.getInt(context.contentResolver, "zen_mode", 0)
            } catch (_: Throwable) {
                0
            }
            if (dndMode != 0) return

            val pattern = if (urgent) CODEC_RING_PATTERN_MS else longArrayOf(0L, 120L, 90L, 120L)
            val vibrator = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                context.getSystemService(VibratorManager::class.java)?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            } ?: return

            if (!vibrator.hasVibrator()) return
            // Use default haptic/vibration attributes instead of USAGE_RINGTONE so Wear OS still
            // buzzes the wrist when watch audio ringer is muted (while still respecting DND above).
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

    private fun wakeDisplayBriefly(context: Context) {
        try {
            val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
            @Suppress("DEPRECATION")
            val wl = pm.newWakeLock(
                PowerManager.SCREEN_BRIGHT_WAKE_LOCK or
                    PowerManager.ACQUIRE_CAUSES_WAKEUP or
                    PowerManager.ON_AFTER_RELEASE,
                "remind:codec_screen_wake",
            )
            wl.setReferenceCounted(false)
            wl.acquire(4_000L)
        } catch (t: Throwable) {
            Log.w(TAG, "Screen wake lock failed: ${t.message}")
        }
    }

    private fun acquireLoopWakeLock(context: Context) {
        releaseLoopWakeLock()
        try {
            val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
            val wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "remind:codec_ring_loop")
            wl.setReferenceCounted(false)
            wl.acquire(RING_DURATION_MS + 3_000L)
            activeLoopWakeLock = wl
        } catch (t: Throwable) {
            Log.w(TAG, "Ring loop wake lock failed: ${t.message}")
        }
    }

    private fun releaseLoopWakeLock() {
        val wl = activeLoopWakeLock
        activeLoopWakeLock = null
        try {
            if (wl != null && wl.isHeld) {
                wl.release()
            }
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

    private fun buildActivityPendingIntent(
        context: Context,
        requestCode: Int,
        intent: Intent,
    ): PendingIntent =
        PendingIntent.getActivity(
            context,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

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
        val isCallLike = ring.isCallbackReady || ring.priority == "urgent" || ring.reason == "approval_pending"
        Log.i(
            TAG,
            "Posting incoming ring id=${ring.id} reason=${ring.reason} isCallLike=$isCallLike canFullScreen=$canFullScreen",
        )

        if (isCallLike) {
            wakeDisplayBriefly(appContext)
        }

        val openIntent = buildOpenCodecIntent(appContext, ring, autoAnswer = false)
        val openPi = buildActivityPendingIntent(appContext, ring.id.hashCode(), openIntent)
        val answerIntent = buildOpenCodecIntent(appContext, ring, autoAnswer = ring.isCallbackReady)
        val answerPi = buildActivityPendingIntent(
            appContext,
            ("answer_" + ring.id).hashCode(),
            answerIntent,
        )

        val titlePrefix = when (ring.reason) {
            "approval_pending" -> "APPROVAL · "
            "callback_ready" -> "CALL · "
            else -> "CODEC · "
        }
        val builder = NotificationCompat.Builder(appContext, CHANNEL_ID)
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
            .setContentIntent(openPi)
            .addAction(0, if (ring.isCallbackReady) "Answer" else "Open", answerPi)

        if (canFullScreen) {
            builder.setFullScreenIntent(openPi, true)
        }

        try {
            nm?.cancel(NOTIFICATION_ID_MISSED)
            nm?.notify(NOTIFICATION_ID_RING, builder.build())
        } catch (t: Throwable) {
            Log.w(TAG, "Posting Codec ring notification failed: ${t.message}")
        }

        startRingLoop(appContext, ring, isCallLike)
    }

    private fun startRingLoop(context: Context, ring: CodecRingAlert, isCallLike: Boolean) {
        synchronized(ringLock) {
            activeRingJob?.cancel()
            acquireLoopWakeLock(context)
            activeRingJob = ringScope.launch {
                try {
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
                } finally {
                    releaseLoopWakeLock()
                }
            }
        }
    }

    private fun postMissedCallbackNotification(context: Context, ring: CodecRingAlert) {
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        nm.cancel(NOTIFICATION_ID_RING)
        val openPi = buildActivityPendingIntent(
            context,
            ("missed_" + ring.id).hashCode(),
            buildOpenCodecIntent(context, ring, autoAnswer = false),
        )
        val playPi = buildActivityPendingIntent(
            context,
            ("missed_play_" + ring.id).hashCode(),
            buildOpenCodecIntent(context, ring, autoAnswer = ring.isCallbackReady),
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
            .setContentIntent(openPi)
            .addAction(0, if (ring.isCallbackReady) "Play" else "Open", playPi)
            .build()
        try {
            nm.notify(NOTIFICATION_ID_MISSED, missed)
        } catch (_: Throwable) {
        }
    }

    private fun buildOpenCodecIntent(
        context: Context,
        ring: CodecRingAlert,
        autoAnswer: Boolean,
    ): Intent =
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
            putExtra(MainActivity.EXTRA_RING_JSON, CodecApprovalParser.toRingJson(ring))
            if (autoAnswer) {
                putExtra(MainActivity.EXTRA_AUTO_ANSWER, true)
            }
        }

    fun stopRinging(context: Context) {
        synchronized(ringLock) {
            activeRingJob?.cancel()
            activeRingJob = null
            releaseLoopWakeLock()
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
