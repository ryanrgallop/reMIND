package dev.remind.wear

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject

data class WearUiState(
    val isRecording: Boolean = false,
    val startedAtMs: Long = 0L,
    val voiceDetected: Boolean = false,
    val pieceActive: Boolean = false,
    val vadEnabled: Boolean = true,
    val uploadOnlyOnCharger: Boolean = false,
    val batteryPercent: Int = -1,
    val isCharging: Boolean = false,
    val phoneConnected: Boolean = false,
    val phoneName: String = "",
    val queuedChunks: Int = 0,
    val queuedBytes: Long = 0L,
    val isSyncing: Boolean = false,
    val lastSyncAtMs: Long = 0L,
    val lastError: String? = null,
) {
    fun toStateJson(deviceName: String): String = JSONObject()
        .put("isRecording", isRecording)
        .put("startedAtMs", startedAtMs)
        .put("voiceDetected", voiceDetected)
        .put("pieceActive", pieceActive)
        .put("vadEnabled", vadEnabled)
        .put("uploadOnlyOnCharger", uploadOnlyOnCharger)
        .put("batteryPercent", batteryPercent)
        .put("isCharging", isCharging)
        .put("queuedChunks", queuedChunks)
        .put("queuedBytes", queuedBytes)
        .put("isSyncing", isSyncing)
        .put("lastSyncAtMs", lastSyncAtMs)
        .put("lastError", lastError ?: "")
        .put("deviceName", deviceName)
        .toString()
}

object WearStore {
    private const val PREFS_NAME = "remind_wear_prefs"
    private const val KEY_UPLOAD_ONLY_CHARGING = "upload_only_on_charger"
    private const val KEY_VAD_ENABLED = "vad_enabled"
    private const val KEY_LAST_SYNC_MS = "last_sync_ms"
    private const val KEY_SHOULD_RECORD = "should_be_recording"
    private const val KEY_CONFIG_UPDATED_AT = "config_updated_at_ms"

    private val _state = MutableStateFlow(WearUiState())
    val state: StateFlow<WearUiState> = _state.asStateFlow()

    val deviceName: String
        get() = listOf(Build.MANUFACTURER, Build.MODEL)
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .joinToString(" ")
            .ifEmpty { "Wear OS Watch" }

    fun init(context: Context) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val battery = readBattery(context)
        _state.update {
            it.copy(
                uploadOnlyOnCharger = prefs.getBoolean(KEY_UPLOAD_ONLY_CHARGING, false),
                vadEnabled = prefs.getBoolean(KEY_VAD_ENABLED, true),
                lastSyncAtMs = prefs.getLong(KEY_LAST_SYNC_MS, 0L),
                batteryPercent = battery.first,
                isCharging = battery.second,
            )
        }
    }

    fun shouldBeRecording(context: Context): Boolean =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_SHOULD_RECORD, false)

    fun setShouldBeRecording(context: Context, value: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_SHOULD_RECORD, value)
            .apply()
    }

    fun configUpdatedAtMs(context: Context): Long =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getLong(KEY_CONFIG_UPDATED_AT, 0L)

    fun applyConfig(
        context: Context,
        uploadOnlyOnCharger: Boolean? = null,
        vadEnabled: Boolean? = null,
        updatedAtMs: Long = System.currentTimeMillis(),
    ): Boolean {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val currentTs = prefs.getLong(KEY_CONFIG_UPDATED_AT, 0L)
        if (updatedAtMs < currentTs) {
            return false
        }
        val editor = prefs.edit().putLong(KEY_CONFIG_UPDATED_AT, updatedAtMs)
        uploadOnlyOnCharger?.let { editor.putBoolean(KEY_UPLOAD_ONLY_CHARGING, it) }
        vadEnabled?.let { editor.putBoolean(KEY_VAD_ENABLED, it) }
        editor.apply()
        _state.update {
            it.copy(
                uploadOnlyOnCharger = uploadOnlyOnCharger ?: it.uploadOnlyOnCharger,
                vadEnabled = vadEnabled ?: it.vadEnabled,
            )
        }
        return true
    }

    fun setUploadOnlyOnCharger(context: Context, enabled: Boolean) {
        applyConfig(context, uploadOnlyOnCharger = enabled)
    }

    fun setVadEnabled(context: Context, enabled: Boolean) {
        applyConfig(context, vadEnabled = enabled)
    }

    fun markSynced(context: Context, atMs: Long = System.currentTimeMillis()) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putLong(KEY_LAST_SYNC_MS, atMs)
            .apply()
        _state.update { it.copy(lastSyncAtMs = atMs, lastError = null) }
    }

    fun refreshBattery(context: Context): Pair<Int, Boolean> {
        val pair = readBattery(context)
        _state.update { it.copy(batteryPercent = pair.first, isCharging = pair.second) }
        return pair
    }

    fun update(transform: (WearUiState) -> WearUiState) {
        _state.update(transform)
    }

    fun readBattery(context: Context): Pair<Int, Boolean> {
        val intent = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            ?: return -1 to false
        val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, 100).coerceAtLeast(1)
        val pct = if (level >= 0) ((level * 100f) / scale).toInt().coerceIn(0, 100) else -1
        val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        val plugged = intent.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0)
        val charging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL ||
            plugged != 0
        return pct to charging
    }
}
