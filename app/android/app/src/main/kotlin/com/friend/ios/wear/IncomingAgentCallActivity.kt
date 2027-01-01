package com.friend.ios.wear

import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.Ringtone
import android.media.RingtoneManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.lang.ref.WeakReference

/**
 * Full-screen incoming call screen for proactive external-agent calls.
 * Rings and vibrates until answered, dismissed, answered on Wear OS, or timed out.
 * Tapping Answer unlocks (if locked) and jumps directly into live two-way voice in MainActivity.
 */
class IncomingAgentCallActivity : Activity() {

    private val mainHandler = Handler(Looper.getMainLooper())

    private var ringId: String = ""
    private var ringJson: String = ""
    private var agentName: String = "Agent"
    private var callTitle: String = ""
    private var callMessage: String = ""

    private var ringtone: Ringtone? = null
    private var vibrator: Vibrator? = null

    @Volatile
    private var answering: Boolean = false
    @Volatile
    private var finishedCall: Boolean = false

    private var statusBadge: TextView? = null
    private var primaryButton: Button? = null

    private val timeoutRunnable = Runnable {
        if (!answering && !finishedCall) {
            finishedCall = true
            stopRinging()
            WearCodecBridge.cancelIncomingPhoneRingNotification(this, ringId, dismissActivity = false)
            finish()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON,
            )
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        if (!loadRingFromIntent(intent)) {
            finish()
            return
        }

        activeInstance = WeakReference(this)
        activeRingId = ringId

        setContentView(buildCallView())
        startRinging()
        mainHandler.postDelayed(timeoutRunnable, RING_TIMEOUT_MS)
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        if (intent == null) return
        val nextId = intent.getStringExtra(WearCodecBridge.EXTRA_INCOMING_RING_ID)?.trim().orEmpty()
        if (nextId.isNotEmpty() && nextId != ringId && !answering) {
            setIntent(intent)
            if (loadRingFromIntent(intent)) {
                activeRingId = ringId
                setContentView(buildCallView())
                mainHandler.removeCallbacks(timeoutRunnable)
                mainHandler.postDelayed(timeoutRunnable, RING_TIMEOUT_MS)
            }
        }
    }

    override fun onDestroy() {
        mainHandler.removeCallbacks(timeoutRunnable)
        stopRinging()
        if (activeRingId == ringId) {
            activeInstance = null
            activeRingId = null
        }
        super.onDestroy()
    }

    private fun loadRingFromIntent(intent: Intent?): Boolean {
        val raw = intent?.getStringExtra(WearCodecBridge.EXTRA_INCOMING_RING_JSON)?.trim().orEmpty()
        val id = intent?.getStringExtra(WearCodecBridge.EXTRA_INCOMING_RING_ID)?.trim().orEmpty()
        if (raw.isEmpty() || id.isEmpty()) return false
        val parsed = runCatching { JSONObject(raw) }.getOrNull() ?: return false
        ringJson = raw
        ringId = id
        agentName = parsed.optString("agent_name", "Agent").ifBlank { "Agent" }
        callTitle = parsed.optString("title", "").trim()
        val replyText = parsed.optString("reply_text", "").trim()
        callMessage = replyText.ifEmpty { parsed.optString("message", "").trim() }
        return true
    }

    private fun dp(value: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP,
        value.toFloat(),
        resources.displayMetrics,
    ).toInt()

    private fun buildCallView(): LinearLayout {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setBackgroundColor(Color.parseColor("#0B0F17"))
            setPadding(dp(28), dp(88), dp(28), dp(56))
        }

        val badge = TextView(this).apply {
            text = "INCOMING AGENT CALL"
            setTextColor(Color.parseColor("#38BDF8"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            typeface = Typeface.DEFAULT_BOLD
            letterSpacing = 0.14f
        }
        statusBadge = badge
        root.addView(badge)

        val nameView = TextView(this).apply {
            text = agentName
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 36f)
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            setPadding(0, dp(24), 0, dp(12))
        }
        root.addView(nameView)

        val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        val isLocked = km?.isKeyguardLocked == true

        if (isLocked) {
            val lockedHint = TextView(this).apply {
                text = "Tap Answer to talk"
                setTextColor(Color.parseColor("#CBD5E1"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
                gravity = Gravity.CENTER
                setPadding(dp(8), dp(8), dp(8), 0)
            }
            root.addView(lockedHint)
        } else {
            if (callTitle.isNotBlank()) {
                val titleView = TextView(this).apply {
                    text = callTitle
                    setTextColor(Color.parseColor("#E2E8F0"))
                    setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
                    gravity = Gravity.CENTER
                    setPadding(0, 0, 0, dp(12))
                }
                root.addView(titleView)
            }

            if (callMessage.isNotBlank() && callMessage != callTitle) {
                val msgView = TextView(this).apply {
                    text = callMessage
                    setTextColor(Color.parseColor("#CBD5E1"))
                    setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
                    gravity = Gravity.CENTER
                    maxLines = 6
                    setPadding(dp(8), dp(8), dp(8), 0)
                }
                root.addView(msgView)
            }
        }

        val spacer = LinearLayout(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f,
            )
        }
        root.addView(spacer)

        val buttonRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT,
            )
        }

        val leftBtn = makePillButton("Later", "#DC2626").apply {
            setOnClickListener { onLaterTapped() }
        }
        val rightBtn = makePillButton("Answer", "#16A34A").apply {
            setOnClickListener { onAnswerTapped() }
        }
        primaryButton = rightBtn

        val lpLeft = LinearLayout.LayoutParams(0, dp(58), 1f).apply { marginEnd = dp(12) }
        val lpRight = LinearLayout.LayoutParams(0, dp(58), 1f).apply { marginStart = dp(12) }
        buttonRow.addView(leftBtn, lpLeft)
        buttonRow.addView(rightBtn, lpRight)
        root.addView(buttonRow)

        return root
    }

    private fun makePillButton(label: String, hexColor: String): Button {
        val bg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(29).toFloat()
            setColor(Color.parseColor(hexColor))
        }
        return Button(this).apply {
            text = label
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
            typeface = Typeface.DEFAULT_BOLD
            isAllCaps = false
            background = bg
        }
    }

    private fun startRinging() {
        val audioManager = getSystemService(Context.AUDIO_SERVICE) as? AudioManager
        val ringerMode = audioManager?.ringerMode ?: AudioManager.RINGER_MODE_NORMAL

        if (ringerMode == AudioManager.RINGER_MODE_NORMAL) {
            try {
                val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                    ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
                val rt = RingtoneManager.getRingtone(applicationContext, uri)
                if (rt != null) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                        rt.audioAttributes = AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                            .build()
                    }
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                        rt.isLooping = true
                    }
                    rt.play()
                    ringtone = rt
                }
            } catch (t: Throwable) {
                Log.w(TAG, "Unable to start incoming call ringtone: ${t.message}")
            }
        }

        if (ringerMode != AudioManager.RINGER_MODE_SILENT) {
            try {
                val vib = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    getSystemService(VibratorManager::class.java)?.defaultVibrator
                } else {
                    @Suppress("DEPRECATION")
                    getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
                }
                if (vib != null && vib.hasVibrator()) {
                    val pattern = longArrayOf(0L, 450L, 350L, 450L, 900L)
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        vib.vibrate(VibrationEffect.createWaveform(pattern, 0))
                    } else {
                        @Suppress("DEPRECATION")
                        vib.vibrate(pattern, 0)
                    }
                    vibrator = vib
                }
            } catch (t: Throwable) {
                Log.w(TAG, "Unable to start incoming call vibration: ${t.message}")
            }
        }
    }

    private fun stopRinging() {
        try {
            ringtone?.stop()
        } catch (_: Throwable) {
        }
        ringtone = null
        try {
            vibrator?.cancel()
        } catch (_: Throwable) {
        }
        vibrator = null
    }

    private fun onAnswerTapped() {
        if (finishedCall || answering) return
        answering = true
        mainHandler.removeCallbacks(timeoutRunnable)
        stopRinging()
        WearCodecBridge.cancelIncomingPhoneRingNotification(this, ringId, dismissActivity = false)
        val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        val fromLockscreen = km?.isKeyguardLocked == true
        Log.i(TAG, "Answer tapped for ring=$ringId fromLockscreen=$fromLockscreen")
        openMainVoiceSheet(fromLockscreen = fromLockscreen)
    }

    private fun openMainVoiceSheet(fromLockscreen: Boolean) {
        if (finishedCall) return
        finishedCall = true
        stopRinging()
        // Pre-stage the ring in WearCompanionPlugin so even if MainActivity's Intent
        // races with Activity/FlutterEngine recreation, Flutter always receives it.
        WearCompanionPlugin.deliverIncomingRing(ringJson, lockscreenCall = fromLockscreen)
        val launch = Intent(this, com.friend.ios.MainActivity::class.java).apply {
            addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP,
            )
            putExtra(WearCodecBridge.EXTRA_INCOMING_RING_JSON, ringJson)
            putExtra(WearCodecBridge.EXTRA_INCOMING_RING_ID, ringId)
            putExtra(WearCodecBridge.EXTRA_LOCKSCREEN_CALL, fromLockscreen)
        }
        startActivity(launch)
        finish()
    }

    private fun onLaterTapped() {
        if (finishedCall) return
        finishedCall = true
        mainHandler.removeCallbacks(timeoutRunnable)
        stopRinging()
        WearCodecBridge.cancelIncomingPhoneRingNotification(this, ringId, dismissActivity = false)
        WearCodecBridge.dismissRingFromPhone(applicationContext, ringId)
        finish()
    }

    companion object {
        private const val TAG = "RemindIncomingCall"
        private const val RING_TIMEOUT_MS = 25_000L

        @Volatile
        private var activeInstance: WeakReference<IncomingAgentCallActivity>? = null
        @Volatile
        private var activeRingId: String? = null

        fun dismissIfShowing(ringId: String) {
            if (ringId.isBlank() || activeRingId != ringId) return
            val activity = activeInstance?.get() ?: return
            activity.runOnUiThread {
                activity.finishedCall = true
                activity.stopRinging()
                activity.finish()
            }
        }
    }
}
