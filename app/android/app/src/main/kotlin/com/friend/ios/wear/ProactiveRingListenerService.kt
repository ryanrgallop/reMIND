package com.friend.ios.wear

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.BufferedReader
import java.io.InputStreamReader
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/**
 * Self-hosted SSE listener for proactive agent calls and wrist approvals.
 * Keeps phone and Wear OS rings sub-second without requiring Firebase/FCM.
 */
class ProactiveRingListenerService : Service() {

    private val running = AtomicBoolean(false)
    private val activeCall = AtomicReference<Call?>(null)
    private val wakeSignal = Object()
    @Volatile
    private var workerThread: Thread? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null

    private val streamClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(15, TimeUnit.SECONDS)
            .retryOnConnectionFailure(true)
            .build()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ensureChannel(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP || !WearBridgeStore.isBackgroundCallsEnabled(applicationContext)) {
            stopSelf()
            return START_NOT_STICKY
        }

        val notification = buildOngoingNotification(this)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
        } catch (t: Throwable) {
            Log.w(TAG, "Unable to enter foreground for proactive ring listener: ${t.message}")
            stopSelf()
            return START_NOT_STICKY
        }

        if (running.compareAndSet(false, true)) {
            registerNetworkCallback()
            val thread = Thread({ runStreamLoop() }, "RemindProactiveRingSSE").apply {
                isDaemon = true
            }
            workerThread = thread
            thread.start()
        } else {
            wakeLoop()
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running.set(false)
        unregisterNetworkCallback()
        activeCall.getAndSet(null)?.cancel()
        wakeLoop()
        workerThread?.interrupt()
        workerThread = null
        super.onDestroy()
    }

    private fun registerNetworkCallback() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val request = NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .build()
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    wakeLoop()
                }
            }
            cm.registerNetworkCallback(request, cb)
            networkCallback = cb
        } catch (t: Throwable) {
            Log.w(TAG, "Network callback registration failed: ${t.message}")
        }
    }

    private fun unregisterNetworkCallback() {
        val cb = networkCallback ?: return
        networkCallback = null
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            cm?.unregisterNetworkCallback(cb)
        } catch (_: Throwable) {
        }
    }

    private fun wakeLoop() {
        synchronized(wakeSignal) {
            wakeSignal.notifyAll()
        }
    }

    private fun sleepInterruptibly(delayMs: Long) {
        synchronized(wakeSignal) {
            if (!running.get()) return
            try {
                wakeSignal.wait(delayMs)
            } catch (_: InterruptedException) {
            }
        }
    }

    private fun runStreamLoop() {
        var backoffMs = INITIAL_BACKOFF_MS
        var forceRefreshNext = false

        while (running.get()) {
            val auth = WearBridgeStore.resolveAuthContext(applicationContext, forceRefresh = forceRefreshNext)
            forceRefreshNext = false
            if (auth == null) {
                sleepInterruptibly(AUTH_WAIT_MS)
                continue
            }

            val url = "${auth.baseUrl}v1/approvals/watch-inbox/stream"
            val request = Request.Builder()
                .url(url)
                .header("Authorization", "Bearer ${auth.accessToken}")
                .header("Accept", "text/event-stream")
                .header("Cache-Control", "no-cache")
                .get()
                .build()

            val call = streamClient.newCall(request)
            activeCall.set(call)
            var receivedHealthyFrame = false
            try {
                call.execute().use { resp ->
                    when {
                        resp.code == 401 -> {
                            forceRefreshNext = true
                            backoffMs = INITIAL_BACKOFF_MS
                        }
                        resp.code == 404 || resp.code == 405 -> {
                            // Older backend without SSE stream: fall back to quiet periodic poll.
                            WearCodecBridge.enqueueWatchInboxSync(applicationContext, throttled = false)
                            backoffMs = LEGACY_POLL_BACKOFF_MS
                        }
                        resp.isSuccessful -> {
                            backoffMs = INITIAL_BACKOFF_MS
                            val body = resp.body
                            if (body != null) {
                                BufferedReader(InputStreamReader(body.byteStream(), Charsets.UTF_8)).use { reader ->
                                    var eventType = "message"
                                    val dataBuf = StringBuilder()
                                    while (running.get()) {
                                        val line = reader.readLine() ?: break
                                        if (line.isEmpty()) {
                                            if (dataBuf.isNotEmpty()) {
                                                val payload = dataBuf.toString()
                                                dataBuf.setLength(0)
                                                if (eventType == "inbox" || eventType == "message") {
                                                    receivedHealthyFrame = true
                                                    WearCodecBridge.processWatchInboxJson(applicationContext, payload)
                                                }
                                            }
                                            eventType = "message"
                                            continue
                                        }
                                        if (line.startsWith(":")) {
                                            receivedHealthyFrame = true
                                            continue
                                        }
                                        if (line.startsWith("event:")) {
                                            eventType = line.substring(6).trim()
                                        } else if (line.startsWith("data:")) {
                                            if (dataBuf.isNotEmpty()) dataBuf.append('\n')
                                            dataBuf.append(line.substring(5).trimStart())
                                        }
                                    }
                                }
                            }
                        }
                        else -> {
                            Log.w(TAG, "Watch inbox SSE stream returned HTTP ${resp.code}")
                        }
                    }
                }
            } catch (t: Throwable) {
                if (running.get()) {
                    Log.d(TAG, "Watch inbox SSE stream interrupted: ${t.message}")
                }
            } finally {
                activeCall.compareAndSet(call, null)
            }

            if (!running.get()) break
            if (receivedHealthyFrame) {
                backoffMs = INITIAL_BACKOFF_MS
            }
            sleepInterruptibly(backoffMs)
            backoffMs = (backoffMs * 2L).coerceAtMost(MAX_BACKOFF_MS)
        }
    }

    companion object {
        private const val TAG = "RemindRingListener"
        private const val CHANNEL_ID = "remind_agent_call_listener_v1"
        private const val NOTIFICATION_ID = 4219
        private const val ACTION_STOP = "com.friend.ios.wear.action.STOP_RING_LISTENER"
        private const val INITIAL_BACKOFF_MS = 3_000L
        private const val MAX_BACKOFF_MS = 30_000L
        private const val AUTH_WAIT_MS = 30_000L
        private const val LEGACY_POLL_BACKOFF_MS = 25_000L

        fun ensureRunning(context: Context) {
            val appContext = context.applicationContext
            if (!WearBridgeStore.isBackgroundCallsEnabled(appContext)) return
            if (!WearBridgeStore.hasStoredAuth(appContext)) return
            val intent = Intent(appContext, ProactiveRingListenerService::class.java)
            try {
                ContextCompat.startForegroundService(appContext, intent)
            } catch (t: Throwable) {
                Log.w(TAG, "Failed starting ProactiveRingListenerService: ${t.message}")
            }
        }

        fun stop(context: Context) {
            val appContext = context.applicationContext
            try {
                appContext.stopService(Intent(appContext, ProactiveRingListenerService::class.java))
            } catch (t: Throwable) {
                Log.w(TAG, "Failed stopping ProactiveRingListenerService: ${t.message}")
            }
        }

        private fun ensureChannel(context: Context) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                val channel = NotificationChannel(
                    CHANNEL_ID,
                    "Agent Call Listener",
                    NotificationManager.IMPORTANCE_MIN,
                ).apply {
                    description = "Keeps proactive agent calls and watch approvals connected without cloud push"
                    setShowBadge(false)
                    enableVibration(false)
                    setSound(null, null)
                }
                nm.createNotificationChannel(channel)
            }
        }

        private fun buildOngoingNotification(context: Context): Notification {
            ensureChannel(context)
            val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
            val pi = launchIntent?.let {
                PendingIntent.getActivity(
                    context,
                    NOTIFICATION_ID,
                    it,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
            }
            return NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(context.applicationInfo.icon)
                .setContentTitle("reMIND")
                .setContentText("Ready for agent calls")
                .setPriority(NotificationCompat.PRIORITY_MIN)
                .setCategory(NotificationCompat.CATEGORY_SERVICE)
                .setOngoing(true)
                .setSilent(true)
                .apply { if (pi != null) setContentIntent(pi) }
                .build()
        }
    }
}
