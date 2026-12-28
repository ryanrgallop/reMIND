package dev.remind.wear.audio

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.wear.ongoing.OngoingActivity
import androidx.wear.ongoing.Status
import dev.remind.wear.R
import dev.remind.wear.WearStore
import dev.remind.wear.sync.WearChunkQueue
import dev.remind.wear.sync.WearSyncManager
import dev.remind.wear.ui.MainActivity
import dev.remind.wear.ui.RemindWatchTile
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

class WearRecorderService : Service() {
    private val running = AtomicBoolean(false)
    private var recordThread: Thread? = null
    @Volatile
    private var audioRecord: AudioRecord? = null
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        when {
            action == ACTION_STOP -> {
                WearStore.setShouldBeRecording(this, false)
                cancelStartPromptNotification(applicationContext)
                stopCapture()
                stopSelf()
                return START_NOT_STICKY
            }
            action == ACTION_START || (intent == null && WearStore.shouldBeRecording(this)) -> {
                if (!running.get()) {
                    if (!promoteForeground()) {
                        val msg = "Tap watch notification to start mic (Wear OS blocks background mic start)"
                        WearStore.update { it.copy(isRecording = false, lastError = msg) }
                        postStartPromptNotification(applicationContext)
                        WearSyncManager.launchBroadcastState(applicationContext)
                        stopSelf()
                        return START_NOT_STICKY
                    }
                    cancelStartPromptNotification(applicationContext)
                    startCapture()
                }
                return START_STICKY
            }
            else -> {
                if (!running.get()) {
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        if (activeInstance === this) {
            activeInstance = null
        }
        stopCapture()
        super.onDestroy()
    }

    private fun releaseRecorderInstance(instance: AudioRecord?) {
        if (instance == null) return
        try {
            instance.stop()
        } catch (_: Throwable) {
        }
        try {
            instance.release()
        } catch (_: Throwable) {
        }
    }

    private fun interruptActiveMicForCodec() {
        try {
            audioRecord?.stop()
        } catch (_: Throwable) {
        }
    }

    private fun promoteForeground(): Boolean {
        ensureNotificationChannel(this)
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notificationBuilder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_remind_ongoing)
            .setContentTitle("reMIND listening")
            .setContentText("Recording audio to watch buffer")
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(openIntent)

        val ongoingStatus = Status.Builder()
            .addTemplate("reMIND · #time#")
            .addPart("time", Status.StopwatchPart(System.currentTimeMillis()))
            .build()

        OngoingActivity.Builder(applicationContext, NOTIFICATION_ID, notificationBuilder)
            .setStaticIcon(R.drawable.ic_remind_ongoing)
            .setTouchIntent(openIntent)
            .setStatus(ongoingStatus)
            .build()
            .apply(applicationContext)

        val notification: Notification = notificationBuilder.build()
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            true
        } catch (t: Throwable) {
            Log.e(TAG, "Unable to start microphone foreground service: ${t.message}")
            false
        }
    }

    @SuppressLint("MissingPermission")
    private fun createStartedAudioRecord(): AudioRecord? {
        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) return null

        val recorder = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf, CHUNK_BYTES * 4),
            )
        } catch (t: Throwable) {
            Log.e(TAG, "AudioRecord init failed: ${t.message}")
            return null
        }

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            return null
        }

        return try {
            recorder.startRecording()
            recorder
        } catch (t: Throwable) {
            Log.e(TAG, "AudioRecord startRecording failed: ${t.message}")
            recorder.release()
            null
        }
    }

    private fun startCapture() {
        val recorder = createStartedAudioRecord()
        if (recorder == null) {
            WearStore.setShouldBeRecording(this, false)
            WearStore.update { it.copy(isRecording = false, lastError = "Mic unavailable — open reMIND on watch") }
            WearSyncManager.launchBroadcastState(applicationContext)
            stopSelf()
            return
        }

        audioRecord = recorder
        running.set(true)
        passiveGate.markPassiveMicAcquired()
        WearStore.setShouldBeRecording(this, true)
        acquirePartialWakeLock()

        activeInstance = this
        val startedAt = System.currentTimeMillis()
        WearStore.refreshBattery(this)
        WearStore.update {
            it.copy(
                isRecording = true,
                startedAtMs = startedAt,
                voiceDetected = false,
                pieceActive = false,
                lastError = null,
            )
        }
        RemindWatchTile.requestUpdate(this)
        WearSyncManager.launchBroadcastState(applicationContext)

        recordThread = Thread({ captureLoop(recorder) }, "remind-wear-recorder").apply { start() }
    }

    private fun stopCapture() {
        if (!running.getAndSet(false)) return
        passiveGate.wakeWaiters()
        try {
            audioRecord?.stop()
        } catch (_: Throwable) {
        }
        try {
            recordThread?.join(2_000L)
        } catch (_: InterruptedException) {
        }
        recordThread = null
        releaseWakeLock()
        WearStore.update {
            it.copy(
                isRecording = false,
                startedAtMs = 0L,
                voiceDetected = false,
                pieceActive = false,
            )
        }
        RemindWatchTile.requestUpdate(this)
        WearChunkQueue.refreshState(this)
        WearSyncManager.launchBroadcastState(applicationContext)
        WearSyncManager.launchDrain(applicationContext)
        WearSyncManager.schedulePendingDrainWork(applicationContext)
    }

    private fun captureLoop(initialRecorder: AudioRecord) {
        val dir = WearChunkQueue.pendingDir(this)
        val pieces = PiecesStateMachine()
        val gate = SpeechGate(assets)
        var recorder: AudioRecord? = initialRecorder
        var writer: OpusBinWriter? = null
        var chunksSinceBatteryCheck = 0
        var consecutiveReadErrors = 0

        try {
            val readBuf = ByteArray(CHUNK_BYTES)
            while (running.get()) {
                if (passiveGate.isGated) {
                    finishPiece(writer)
                    writer = null
                    pieces.reset()
                    WearStore.update { it.copy(voiceDetected = false, pieceActive = false) }
                    releaseRecorderInstance(recorder)
                    recorder = null
                    audioRecord = null
                    passiveGate.markPassiveMicReleased()
                    passiveGate.awaitWhileGated { running.get() }
                    if (!running.get()) break
                    val resumed = createStartedAudioRecord()
                    if (resumed == null) {
                        val err = "Watch mic unavailable after Codec turn — tap Start to resume"
                        WearStore.setShouldBeRecording(this, false)
                        WearStore.update { it.copy(lastError = err) }
                        postStartPromptNotification(applicationContext, title = "reMIND mic paused", body = "Tap to resume recording")
                        running.set(false)
                        break
                    }
                    recorder = resumed
                    audioRecord = resumed
                    passiveGate.markPassiveMicAcquired()
                    consecutiveReadErrors = 0
                    continue
                }

                val activeRecorder = recorder ?: break
                val read = activeRecorder.read(readBuf, 0, readBuf.size)
                if (read <= 0) {
                    if (!running.get()) break
                    if (passiveGate.isGated) continue
                    consecutiveReadErrors++
                    Log.w(TAG, "AudioRecord.read returned $read (streak=$consecutiveReadErrors)")
                    if (consecutiveReadErrors >= MAX_READ_ERROR_STREAK) {
                        val recovered = recoverRecorder(activeRecorder)
                        if (recovered != null) {
                            recorder = recovered
                            audioRecord = recovered
                            consecutiveReadErrors = 0
                            Log.i(TAG, "Recovered AudioRecord after transient interruption")
                            continue
                        }
                        val err = "Watch mic interrupted — tap Start to resume"
                        WearStore.setShouldBeRecording(this, false)
                        WearStore.update { it.copy(lastError = err) }
                        postStartPromptNotification(applicationContext, title = "reMIND mic paused", body = "Tap to resume recording")
                        running.set(false)
                        break
                    }
                    try {
                        Thread.sleep(250L)
                    } catch (_: InterruptedException) {
                        break
                    }
                    continue
                }
                consecutiveReadErrors = 0

                val chunk = readBuf.copyOf(read)
                val now = System.currentTimeMillis()
                val vadEnabled = WearStore.state.value.vadEnabled
                val voiced = if (vadEnabled) {
                    try {
                        gate.hasVoice(chunk, read)
                    } catch (t: Throwable) {
                        Log.w(TAG, "VAD error, treating frame as voiced: ${t.message}")
                        true
                    }
                } else {
                    true
                }

                if (WearStore.state.value.voiceDetected != voiced) {
                    WearStore.update { it.copy(voiceDetected = voiced) }
                }

                try {
                    when (val action = pieces.onChunk(chunk, voiced, now, vadEnabled)) {
                        is PiecesStateMachine.Action.Begin -> {
                            writer = OpusBinWriter(dir, action.startedAtMs).also { w ->
                                for (leadChunk in action.leadChunks) {
                                    w.writePcm(leadChunk)
                                }
                                w.writePcm(chunk)
                            }
                            WearStore.update { it.copy(pieceActive = true) }
                        }
                        is PiecesStateMachine.Action.Append -> {
                            writer?.writePcm(chunk)
                        }
                        is PiecesStateMachine.Action.End -> {
                            finishPiece(writer)
                            writer = null
                            WearStore.update { it.copy(pieceActive = false) }
                        }
                        is PiecesStateMachine.Action.Roll -> {
                            finishPiece(writer)
                            writer = OpusBinWriter(dir, action.nextStartedAtMs).also { it.writePcm(chunk) }
                        }
                        null -> Unit
                    }
                } catch (t: Throwable) {
                    Log.e(TAG, "Piece encode error (continuing capture): ${t.message}", t)
                    try {
                        finishPiece(writer)
                    } catch (_: Throwable) {
                    }
                    writer = null
                    WearStore.update { it.copy(pieceActive = false) }
                }

                if (++chunksSinceBatteryCheck >= BATTERY_CHECK_EVERY_CHUNKS) {
                    chunksSinceBatteryCheck = 0
                    renewPartialWakeLock()
                    val (pct, charging) = WearStore.refreshBattery(this)
                    if (!charging && pct in 1..LOW_BATTERY_STOP_PERCENT) {
                        Log.i(TAG, "Stopping capture due to low watch battery ($pct%)")
                        WearStore.setShouldBeRecording(this, false)
                        WearStore.update { it.copy(lastError = "Paused at $pct% battery") }
                        running.set(false)
                        break
                    }
                    if (charging && WearStore.state.value.queuedChunks > 0 && !WearStore.state.value.isSyncing) {
                        WearSyncManager.launchDrain(applicationContext)
                    }
                }
            }
        } catch (t: Throwable) {
            Log.e(TAG, "Capture loop fatal error: ${t.message}", t)
            WearStore.setShouldBeRecording(this, false)
            WearStore.update { it.copy(lastError = "Watch recorder stopped: ${t.message ?: t.javaClass.simpleName}") }
            postStartPromptNotification(applicationContext, title = "reMIND stopped", body = "Tap to resume recording")
        } finally {
            finishPiece(writer)
            gate.close()
            releaseRecorderInstance(recorder)
            if (recorder != null && audioRecord === recorder) {
                audioRecord = null
            }
            passiveGate.markPassiveMicReleased()
            running.set(false)
            releaseWakeLock()
            WearStore.update {
                it.copy(
                    isRecording = false,
                    startedAtMs = 0L,
                    voiceDetected = false,
                    pieceActive = false,
                )
            }
            RemindWatchTile.requestUpdate(this)
            WearSyncManager.launchBroadcastState(applicationContext)
            WearSyncManager.launchDrain(applicationContext)
            WearSyncManager.schedulePendingDrainWork(applicationContext)
            stopSelf()
        }
    }

    private fun recoverRecorder(oldRecorder: AudioRecord): AudioRecord? {
        try {
            oldRecorder.stop()
        } catch (_: Throwable) {
        }
        try {
            oldRecorder.release()
        } catch (_: Throwable) {
        }
        for (attempt in 1..3) {
            if (!running.get()) return null
            try {
                Thread.sleep(1_000L * attempt)
            } catch (_: InterruptedException) {
                return null
            }
            val fresh = createStartedAudioRecord()
            if (fresh != null) return fresh
        }
        return null
    }

    private fun finishPiece(writer: OpusBinWriter?) {
        val completed: File = writer?.finish() ?: return
        Log.i(TAG, "Finished audio piece ${completed.name} (${completed.length()} bytes)")
        WearChunkQueue.trim(this)
        WearChunkQueue.refreshState(this)
        WearSyncManager.schedulePendingDrainWork(applicationContext)
        WearSyncManager.launchBroadcastState(applicationContext)
        WearSyncManager.launchDrain(applicationContext)
    }

    private fun acquirePartialWakeLock() {
        releaseWakeLock()
        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "reMIND:WearRecorder").apply {
            setReferenceCounted(false)
            acquire(WAKELOCK_WINDOW_MS)
        }
    }

    private fun renewPartialWakeLock() {
        val lock = wakeLock
        if (lock != null) {
            try {
                lock.acquire(WAKELOCK_WINDOW_MS)
            } catch (_: Throwable) {
            }
        } else {
            acquirePartialWakeLock()
        }
    }

    private fun releaseWakeLock() {
        wakeLock?.let {
            if (it.isHeld) {
                try {
                    it.release()
                } catch (_: Throwable) {
                }
            }
        }
        wakeLock = null
    }

    companion object {
        private const val TAG = "RemindWearRecorder"
        private const val CHANNEL_ID = "remind_wear_recording"
        private const val PROMPT_CHANNEL_ID = "remind_wear_start_prompt"
        private const val NOTIFICATION_ID = 4201
        private const val PROMPT_NOTIFICATION_ID = 4202
        private const val SAMPLE_RATE = 16_000
        private const val CHUNK_BYTES = (SAMPLE_RATE * 2 * PiecesStateMachine.CHUNK_MS / 1000L).toInt()
        private const val BATTERY_CHECK_EVERY_CHUNKS = 150 // ~30s at 200ms/chunk
        private const val LOW_BATTERY_STOP_PERCENT = 10
        private const val WAKELOCK_WINDOW_MS = 15 * 60 * 1000L
        private const val MAX_READ_ERROR_STREAK = 8

        const val ACTION_START = "dev.remind.wear.ACTION_START"
        const val ACTION_STOP = "dev.remind.wear.ACTION_STOP"

        private val passiveGate = PassiveRecordingGate()
        @Volatile
        private var activeInstance: WearRecorderService? = null

        fun pauseForCodec(timeoutMs: Long = 1_500L): Boolean =
            passiveGate.acquire(timeoutMs = timeoutMs) {
                activeInstance?.interruptActiveMicForCodec()
            }

        fun resumeAfterCodec() {
            passiveGate.release()
        }

        fun releaseAllCodecHolds() {
            passiveGate.releaseAll()
        }

        private fun ensureNotificationChannel(context: Context) {
            val nm = context.getSystemService(NotificationManager::class.java)
            if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        CHANNEL_ID,
                        "reMIND Recording",
                        NotificationManager.IMPORTANCE_LOW,
                    ).apply {
                        description = "Active audio capture indicator on the watch"
                        setShowBadge(false)
                    },
                )
            }
            if (nm.getNotificationChannel(PROMPT_CHANNEL_ID) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        PROMPT_CHANNEL_ID,
                        "reMIND Start Prompt",
                        NotificationManager.IMPORTANCE_HIGH,
                    ).apply {
                        description = "Tap to start recording when requested from your phone"
                    },
                )
            }
        }

        fun postStartPromptNotification(
            context: Context,
            title: String = "Tap to start reMIND",
            body: String = "Wear OS requires a tap on the watch to open the mic",
        ) {
            try {
                ensureNotificationChannel(context)
                val launch = Intent(context, MainActivity::class.java)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra(MainActivity.EXTRA_AUTO_START, true)
                val tapPending = PendingIntent.getActivity(
                    context,
                    PROMPT_NOTIFICATION_ID,
                    launch,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                val notification = NotificationCompat.Builder(context, PROMPT_CHANNEL_ID)
                    .setSmallIcon(R.drawable.ic_remind_ongoing)
                    .setContentTitle(title)
                    .setContentText(body)
                    .setPriority(NotificationCompat.PRIORITY_HIGH)
                    .setCategory(NotificationCompat.CATEGORY_REMINDER)
                    .setAutoCancel(true)
                    .setContentIntent(tapPending)
                    .build()
                context.getSystemService(NotificationManager::class.java)
                    .notify(PROMPT_NOTIFICATION_ID, notification)
            } catch (t: Throwable) {
                Log.w(TAG, "Unable to post start prompt notification: ${t.message}")
            }
        }

        fun cancelStartPromptNotification(context: Context) {
            try {
                context.getSystemService(NotificationManager::class.java)
                    .cancel(PROMPT_NOTIFICATION_ID)
            } catch (_: Throwable) {
            }
        }

        fun start(context: Context) {
            ContextCompat.startForegroundService(
                context,
                Intent(context, WearRecorderService::class.java).setAction(ACTION_START),
            )
        }

        fun stop(context: Context) {
            context.startService(
                Intent(context, WearRecorderService::class.java).setAction(ACTION_STOP),
            )
        }
    }
}
