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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

class WearRecorderService : Service() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val running = AtomicBoolean(false)
    private var recordThread: Thread? = null
    @Volatile
    private var audioRecord: AudioRecord? = null
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopCapture()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_START -> {
                if (!running.get()) {
                    if (!promoteForeground()) {
                        WearStore.update { it.copy(isRecording = false, lastError = "Open reMIND on watch to start mic") }
                        serviceScope.launch { WearSyncManager.broadcastState(this@WearRecorderService) }
                        stopSelf()
                        return START_NOT_STICKY
                    }
                    startCapture()
                }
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
        stopCapture()
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun promoteForeground(): Boolean {
        ensureNotificationChannel()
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

    private fun ensureNotificationChannel() {
        val nm = getSystemService(NotificationManager::class.java)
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
    }

    @SuppressLint("MissingPermission")
    private fun startCapture() {
        val minBuf = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) {
            WearStore.update { it.copy(isRecording = false, lastError = "Microphone unavailable") }
            stopSelf()
            return
        }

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
            WearStore.update { it.copy(isRecording = false, lastError = "Mic permission required") }
            stopSelf()
            return
        }

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            WearStore.update { it.copy(isRecording = false, lastError = "Mic init failed") }
            stopSelf()
            return
        }

        try {
            recorder.startRecording()
        } catch (t: Throwable) {
            recorder.release()
            WearStore.update { it.copy(isRecording = false, lastError = "Mic start failed") }
            stopSelf()
            return
        }

        audioRecord = recorder
        running.set(true)
        acquirePartialWakeLock()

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
        serviceScope.launch { WearSyncManager.broadcastState(this@WearRecorderService) }

        recordThread = Thread({ captureLoop(recorder) }, "remind-wear-recorder").apply { start() }
    }

    private fun stopCapture() {
        if (!running.getAndSet(false)) return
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
        serviceScope.launch {
            WearSyncManager.broadcastState(this@WearRecorderService)
            WearSyncManager.drainIfAllowed(this@WearRecorderService)
        }
    }

    private fun captureLoop(recorder: AudioRecord) {
        val dir = WearChunkQueue.pendingDir(this)
        val pieces = PiecesStateMachine()
        val gate = SpeechGate(assets)
        var writer: OpusBinWriter? = null
        var chunksSinceBatteryCheck = 0

        try {
            val readBuf = ByteArray(CHUNK_BYTES)
            while (running.get()) {
                val read = recorder.read(readBuf, 0, readBuf.size)
                if (read <= 0) {
                    if (!running.get()) break
                    continue
                }
                val chunk = readBuf.copyOf(read)
                val now = System.currentTimeMillis()
                val vadEnabled = WearStore.state.value.vadEnabled
                val voiced = if (vadEnabled) gate.hasVoice(chunk, read) else true

                if (WearStore.state.value.voiceDetected != voiced) {
                    WearStore.update { it.copy(voiceDetected = voiced) }
                }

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

                if (++chunksSinceBatteryCheck >= BATTERY_CHECK_EVERY_CHUNKS) {
                    chunksSinceBatteryCheck = 0
                    val (pct, charging) = WearStore.refreshBattery(this)
                    if (!charging && pct in 1..LOW_BATTERY_STOP_PERCENT) {
                        Log.i(TAG, "Stopping capture due to low watch battery ($pct%)")
                        WearStore.update { it.copy(lastError = "Paused at $pct% battery") }
                        running.set(false)
                        break
                    }
                }
            }
        } catch (t: Throwable) {
            Log.e(TAG, "Capture loop error: ${t.message}", t)
        } finally {
            finishPiece(writer)
            gate.close()
            try {
                recorder.stop()
            } catch (_: Throwable) {
            }
            try {
                recorder.release()
            } catch (_: Throwable) {
            }
            if (audioRecord === recorder) {
                audioRecord = null
            }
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
            serviceScope.launch {
                WearSyncManager.broadcastState(this@WearRecorderService)
                WearSyncManager.drainIfAllowed(this@WearRecorderService)
            }
            stopSelf()
        }
    }

    private fun finishPiece(writer: OpusBinWriter?) {
        val completed: File = writer?.finish() ?: return
        Log.i(TAG, "Finished audio piece ${completed.name} (${completed.length()} bytes)")
        WearChunkQueue.trim(this)
        WearChunkQueue.refreshState(this)
        serviceScope.launch {
            WearSyncManager.broadcastState(this@WearRecorderService)
            WearSyncManager.drainIfAllowed(this@WearRecorderService)
        }
    }

    private fun acquirePartialWakeLock() {
        releaseWakeLock()
        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "reMIND:WearRecorder").apply {
            setReferenceCounted(false)
            acquire(60 * 60 * 1000L)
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
        private const val NOTIFICATION_ID = 4201
        private const val SAMPLE_RATE = 16_000
        private const val CHUNK_BYTES = (SAMPLE_RATE * 2 * PiecesStateMachine.CHUNK_MS / 1000L).toInt()
        private const val BATTERY_CHECK_EVERY_CHUNKS = 150 // ~30s at 200ms/chunk
        private const val LOW_BATTERY_STOP_PERCENT = 10

        const val ACTION_START = "dev.remind.wear.ACTION_START"
        const val ACTION_STOP = "dev.remind.wear.ACTION_STOP"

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
