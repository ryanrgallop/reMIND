package com.friend.ios

import android.app.KeyguardManager
import android.content.Intent
import android.content.IntentFilter
import android.content.Context
import android.os.Build
import android.os.BatteryManager
import android.os.PowerManager
import android.os.SystemClock
import android.view.WindowManager
import com.friend.ios.ble.BleHostApiImpl
import com.friend.ios.phonecalls.PhoneCallsPlugin
import com.friend.ios.ble.OmiBleForegroundService
import com.friend.ios.ble.OmiBleManager
import com.friend.ios.ble.OmiCompanionManager
import com.friend.ios.batch.CaptureAdmissionPolicy
import com.friend.ios.batch.OmiBackgroundAudioStreamer
import com.friend.ios.batch.CaptureAdmissionLatch
import com.friend.ios.phonemic.*
import com.friend.ios.sync.SyncTransferForegroundService
import com.friend.ios.sync.SyncTransferPlugin
import android.os.Bundle
import androidx.annotation.NonNull
import android.Manifest
import android.content.pm.PackageManager
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel

class MainActivity: FlutterActivity() {
    private val CHANNEL = "com.friend.ios/notifyOnKill"
    private val NATIVE_BLE_TRANSCRIPT_CHANNEL = "com.friend.ios/native_ble_transcript"
    private var bleHostApiImpl: BleHostApiImpl? = null
    private var deviceCalendarPlugin: DeviceCalendarPlugin? = null
    private var lockscreenCallActive: Boolean = false
    private var voiceKeepScreenOn: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleIncomingAgentCallIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIncomingAgentCallIntent(intent)
    }

    private fun setLockscreenWindowFlags() {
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
    }

    private fun updateKeepScreenOnFlag() {
        if (lockscreenCallActive || voiceKeepScreenOn) {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    private fun setVoiceKeepScreenOn(enabled: Boolean) {
        voiceKeepScreenOn = enabled
        updateKeepScreenOnFlag()
    }

    private fun clearLockscreenWindowFlags() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(false)
            setTurnScreenOn(false)
        } else {
            @Suppress("DEPRECATION")
            window.clearFlags(
                WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or
                    WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON,
            )
        }
        updateKeepScreenOnFlag()
    }

    private fun endLockscreenCall() {
        val wasLockscreen = lockscreenCallActive
        lockscreenCallActive = false
        clearLockscreenWindowFlags()
        if (wasLockscreen) {
            val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
            if (km?.isKeyguardLocked == true) {
                moveTaskToBack(true)
            }
        }
    }

    private fun handleIncomingAgentCallIntent(intent: Intent?) {
        val ringJson = intent?.getStringExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_INCOMING_RING_JSON)
            ?.trim()
            .orEmpty()
        if (ringJson.isEmpty()) return
        val ringId = intent?.getStringExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_INCOMING_RING_ID)
            ?.trim()
            .orEmpty()
        val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
        val isLockscreenCall =
            (intent?.getBooleanExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_LOCKSCREEN_CALL, false) == true) ||
                (km?.isKeyguardLocked == true)
        if (isLockscreenCall) {
            lockscreenCallActive = true
            setLockscreenWindowFlags()
        }
        if (ringId.isNotEmpty()) {
            com.friend.ios.wear.WearCodecBridge.cancelIncomingPhoneRingNotification(this, ringId)
        }
        intent?.removeExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_INCOMING_RING_JSON)
        intent?.removeExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_INCOMING_RING_ID)
        intent?.removeExtra(com.friend.ios.wear.WearCodecBridge.EXTRA_LOCKSCREEN_CALL)
        com.friend.ios.wear.WearCompanionPlugin.deliverIncomingRing(ringJson, lockscreenCall = isLockscreenCall)
    }

    override fun configureFlutterEngine(@NonNull flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        com.friend.ios.ondevice.OnDeviceBackgroundWorker.attach(this, flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "com.omi/device_health_policy").setMethodCallHandler { call, result ->
            if (call.method != "setPolicy") { result.notImplemented() } else {
                com.friend.ios.ble.DeviceHealthPersistence.setPolicy(applicationContext,
                    call.argument<Boolean>("enabled") == true, call.argument<Number>("epoch")!!.toLong(), call.argument<Boolean>("retire") == true)
                result.success(null)
            }
        }


        com.friend.ios.ondevice.PhoneBatteryChannel.register(this, flutterEngine)
        // On-device live preview for local-preview listen sessions (display only).
        com.friend.ios.livepreview.LivePreviewPlugin.register(this, flutterEngine)

        // Register Phone Calls Plugin
        PhoneCallsPlugin.registerWith(flutterEngine, this)

        // Read-only device calendars (CalendarContract) for meeting context
        deviceCalendarPlugin = DeviceCalendarPlugin.register(flutterEngine, this)

        // Wear OS companion bridge (reMIND Wear)
        com.friend.ios.wear.WearCompanionPlugin.register(
            flutterEngine,
            this,
            onEndLockscreenCall = { runOnUiThread { endLockscreenCall() } },
            onSetVoiceKeepScreenOn = { enabled -> runOnUiThread { setVoiceKeepScreenOn(enabled) } },
        )

        // Register Native BLE Pigeon APIs
        OmiBleManager.initialize(application)
        getSharedPreferences("FlutterSharedPreferences", MODE_PRIVATE)
            .edit()
            .putBoolean("flutter.nativeBleForegroundReady", false)
            .apply()
        OmiBleManager.isFlutterAlive = true
        OmiBleManager.instance.flutterApi = BleFlutterApi(flutterEngine.dartExecutor.binaryMessenger)
        val hostApi = BleHostApiImpl { this }
        hostApi.initCompanionManager(this)
        bleHostApiImpl = hostApi
        BleHostApi.setUp(flutterEngine.dartExecutor.binaryMessenger, hostApi)

        // Register Native Phone Mic Pigeon APIs
        PhoneMicController.initialize(application)
        PhoneMicController.instance.bindFlutterApi(PhoneMicFlutterApi(flutterEngine.dartExecutor.binaryMessenger))
        PhoneMicHostApi.setUp(flutterEngine.dartExecutor.binaryMessenger, PhoneMicHostApiImpl(PhoneMicController.instance))
        SyncTransferPlugin.register(flutterEngine, this)
        TtsMp3DecoderPlugin.register(flutterEngine)
        ChatVideoSamplerPlugin.register(flutterEngine, this)
        TtsPcmPlayerPlugin.register(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, NATIVE_BLE_TRANSCRIPT_CHANNEL).setMethodCallHandler {
            call, result ->
            if (call.method == "drain") {
                result.success(OmiBackgroundAudioStreamer.drainCachedTranscriptMessages())
            } else {
                result.notImplemented()
            }
        }

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "com.omi/capture_policy").setMethodCallHandler {
            call, result ->
            if (call.method == "getRevision") {
                result.success(CaptureAdmissionLatch.highWaterRevision())
                return@setMethodCallHandler
            }
            if (call.method != "setMuted") {
                result.notImplemented()
                return@setMethodCallHandler
            }
            val muted = call.argument<Boolean>("muted")
            val revision = when (val raw = call.argument<Any>("revision")) {
                is Int -> raw.toLong()
                is Long -> raw
                else -> null
            }
            if (muted == null || revision == null || revision < 0) {
                result.error("invalid_capture_policy", "muted must be bool and revision must be nonnegative", null)
                return@setMethodCallHandler
            }
            val persisted = runCatching {
                getSharedPreferences("FlutterSharedPreferences", MODE_PRIVATE)
                    .getString("flutter.capturePolicy", null)
            }.getOrNull()?.let(CaptureAdmissionPolicy::parse)
            if (revision < (persisted?.revision ?: 0L)) {
                result.error("stale_capture_policy", "capture policy revision is older than durable state", null)
                return@setMethodCallHandler
            }
            // Release only after the canonical unmuted revision is visible.
            // Mute does not depend on storage succeeding.
            if (!muted && (persisted == null || persisted.muted || persisted.revision != revision)) {
                result.error("capture_policy_not_durable", "unmuted policy is not durably persisted", null)
                return@setMethodCallHandler
            }
            if (!CaptureAdmissionLatch.apply(muted, revision)) {
                result.error("stale_capture_policy", "capture policy revision is older or conflicts", null)
                return@setMethodCallHandler
            }
            result.success(true)
        }

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "com.omi/bg_service_lock").setMethodCallHandler { call, result ->
            if (call.method != "release") { result.notImplemented(); return@setMethodCallHandler }
            var released = 0
            id.flutter.flutter_background_service.BackgroundService.lockStatic?.let { lock ->
                while (lock.isHeld) { lock.release(); released++ }
            }
            result.success(released)
        }

        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL).setMethodCallHandler {
            call, result ->
            if(call.method == "setNotificationOnKillService"){
                 val title = call.argument<String>("title")
                val description = call.argument<String>("description")

                val serviceIntent = Intent(this, NotificationOnKillService::class.java)

                serviceIntent.putExtra("title", title)
                serviceIntent.putExtra("description", description)

                startService(serviceIntent)
                result.success(true)
            }else{
                result.notImplemented()
            }
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)

        // Handle CompanionDeviceManager chooser result
        val address = bleHostApiImpl?.onActivityResult(requestCode, resultCode, data)
        if (address != null) {
            // Device selected — start foreground service (Dart will call manageDevice)
            OmiBleForegroundService.startService(this, address, caller = "MainActivity.onActivityResult")
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        deviceCalendarPlugin?.onRequestPermissionsResult(requestCode, grantResults)
    }

    override fun onResume() {
        super.onResume()
        if (lockscreenCallActive) {
            val km = getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
            if (km?.isKeyguardLocked == false) {
                clearLockscreenWindowFlags()
            }
        }
        OmiBleManager.isAppForeground = true
        OmiBleForegroundService.instance?.recordPermissionStates()
    }

    override fun onPause() {
        OmiBleManager.isAppForeground = false
        super.onPause()
    }

    override fun onDestroy() {
        // The engine dies with the activity whether or not it is finishing, so these flags
        // must clear outside the isFinishing guard — a system-initiated destroy otherwise
        // leaves native deferring audio to an engine that is gone (issue #10847).
        // configureFlutterEngine re-arms both on the next attach.
        OmiBleManager.isFlutterAlive = false
        // Dart owns transfer lifetime; once the engine is gone the FGS cannot
        // finish a sync and must not keep the notification/wake lock.
        SyncTransferForegroundService.stop(this)
        getSharedPreferences("FlutterSharedPreferences", MODE_PRIVATE)
            .edit()
            .putBoolean("flutter.nativeBleForegroundReady", false)
            .apply()
        if (isFinishing) {
            // Engine + main isolate die with the activity; a live capture session must not outlive its consumer.
            if (PhoneMicController.isInitialized) PhoneMicController.instance.onFlutterEngineDestroyed()
            // Background Mode and Transcribe Later both need the foreground service to keep
            // the device connected/capturing after a task close. With both off (default),
            // tear it down so the device disconnects when the app is closed.
            val bleServiceMustPersist = OmiBleForegroundService.isPersistentModeEnabled(this)
            if (!bleServiceMustPersist) {
                OmiBleForegroundService.stopService(this)
            }
            if (DeviceDiagnosticsLifecyclePolicy.shouldMarkRunClosed(isFinishing, bleServiceMustPersist)) {
                getSharedPreferences("ble_diagnostics", MODE_PRIVATE)
                    .edit()
                    .putBoolean("run_open", false)
                    .apply()
            }
        }
        super.onDestroy()
    }
}
