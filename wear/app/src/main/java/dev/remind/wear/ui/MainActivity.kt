package dev.remind.wear.ui

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.wear.compose.foundation.lazy.ScalingLazyColumn
import androidx.wear.compose.foundation.lazy.rememberScalingLazyListState
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.MaterialTheme
import androidx.wear.compose.material.PositionIndicator
import androidx.wear.compose.material.Scaffold
import androidx.wear.compose.material.Switch
import androidx.wear.compose.material.Text
import androidx.wear.compose.material.TimeText
import androidx.wear.compose.material.ToggleChip
import androidx.wear.compose.material.ToggleChipDefaults
import dev.remind.wear.WearStore
import dev.remind.wear.WearUiState
import dev.remind.wear.audio.WearRecorderService
import dev.remind.wear.sync.WearChunkQueue
import dev.remind.wear.sync.WearCodecBridge
import dev.remind.wear.sync.WearCodecStore
import dev.remind.wear.sync.WearSyncManager
import kotlinx.coroutines.delay

private val Surface0 = Color(0xFF0A071D)
private val Surface1 = Color(0xFF161133)
private val BorderGlow = Color(0xFF3E3178)
private val HermesOrange = Color(0xFFEA6A2A)
private val CyberCyan = Color(0xFF38E8FF)
private val DuskMagenta = Color(0xFFE04F9E)
private val TextPrimary = Color(0xFFF5F1EC)
private val TextSecondary = Color(0xFFB3A9C9)
private val CodecGreen = Color(0xFF28F5A0)

class MainActivity : ComponentActivity() {
    private var startAfterPermission = false
    private var startCodecPttAfterPermission = false
    private val showCodecScreen = mutableStateOf(false)

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions(),
    ) { grants ->
        val micGranted = grants[Manifest.permission.RECORD_AUDIO] == true || hasMicPermission()
        if (micGranted) {
            if (startAfterPermission) {
                startAfterPermission = false
                WearRecorderService.start(this)
            }
            if (startCodecPttAfterPermission) {
                startCodecPttAfterPermission = false
                WearCodecBridge.startPushToTalk(applicationContext)
            }
        } else {
            startAfterPermission = false
            startCodecPttAfterPermission = false
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WearStore.refreshBattery(this)
        WearChunkQueue.refreshState(this)
        WearCodecStore.init(this)

        applyLaunchIntent(intent)

        setContent {
            MaterialTheme {
                val state by WearStore.state.collectAsStateWithLifecycle()
                val codecState by WearCodecStore.state.collectAsStateWithLifecycle()
                val codecOpen by showCodecScreen
                var codecGraceAwake by remember { mutableStateOf(false) }

                LaunchedEffect(codecOpen, codecState.isTurnActive, codecState.activeRing?.id, codecState.activeApproval?.id) {
                    if (!codecOpen) {
                        codecGraceAwake = false
                        return@LaunchedEffect
                    }
                    codecGraceAwake = true
                    if (!codecState.isTurnActive && codecState.activeRing == null && codecState.activeApproval == null) {
                        delay(25_000L)
                        codecGraceAwake = false
                    }
                }

                val keepScreenAwake = codecOpen && (
                    codecState.isTurnActive ||
                        codecState.activeRing != null ||
                        codecState.activeApproval != null ||
                        codecGraceAwake
                    )
                DisposableEffect(keepScreenAwake) {
                    if (keepScreenAwake) {
                        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    } else {
                        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    }
                    onDispose {
                        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    }
                }

                LaunchedEffect(Unit) {
                    WearSyncManager.launchBroadcastState(applicationContext)
                    WearSyncManager.launchDrain(applicationContext)
                    WearCodecBridge.launchSyncAgents(applicationContext)
                }

                if (codecOpen) {
                    CodecScreen(
                        state = codecState,
                        phoneConnected = state.phoneConnected,
                        onStepAgent = { delta ->
                            WearCodecStore.stepAgent(applicationContext, delta)
                        },
                        onToggleInputMode = {
                            WearCodecStore.toggleInputMode(applicationContext)
                        },
                        onStartPushToTalk = {
                            ensureMicAndStartCodecPtt()
                        },
                        onFinishPushToTalk = {
                            WearCodecBridge.finishPushToTalk(applicationContext)
                        },
                        onCancelTurn = {
                            WearCodecBridge.cancelActiveTurn(applicationContext)
                        },
                        onDetachTurn = {
                            WearCodecBridge.detachActiveTurn(applicationContext)
                        },
                        onScreenClosed = {
                            WearCodecBridge.onCodecScreenClosed(applicationContext)
                        },
                        onRefreshAgents = {
                            WearCodecBridge.launchSyncAgents(applicationContext)
                        },
                        onApprovalDecision = { approvalId, decision ->
                            WearCodecBridge.submitApprovalDecision(applicationContext, approvalId, decision)
                        },
                        onAckRing = { ringId, dismiss ->
                            WearCodecBridge.ackRing(applicationContext, ringId, dismiss)
                        },
                        onAnswerCallbackRing = { ring ->
                            WearCodecBridge.answerCallbackRing(applicationContext, ring)
                        },
                        onBack = {
                            WearCodecBridge.onCodecScreenClosed(applicationContext)
                            showCodecScreen.value = false
                        },
                    )
                } else {
                    RemindWatchScreen(
                        state = state,
                        activeAgentName = codecState.activeAgent?.label,
                        pendingApprovalsCount = codecState.pendingApprovals.size,
                        hasIncomingRing = codecState.activeRing != null,
                        onOpenCodec = {
                            WearCodecBridge.launchSyncAgents(applicationContext)
                            showCodecScreen.value = true
                        },
                        onToggleRecord = {
                            if (state.isRecording) {
                                WearRecorderService.stop(this@MainActivity)
                            } else {
                                ensureMicAndStart()
                            }
                        },
                        onToggleChargingOnly = { enabled ->
                            WearStore.setUploadOnlyOnCharger(this@MainActivity, enabled)
                            WearSyncManager.launchSyncConfig(applicationContext)
                            WearSyncManager.launchBroadcastState(applicationContext)
                            if (enabled) {
                                WearSyncManager.schedulePendingDrainWork(applicationContext)
                            } else {
                                WearSyncManager.launchDrain(applicationContext)
                            }
                        },
                        onToggleVad = { enabled ->
                            WearStore.setVadEnabled(this@MainActivity, enabled)
                            WearSyncManager.launchSyncConfig(applicationContext)
                            WearSyncManager.launchBroadcastState(applicationContext)
                        },
                        onSyncNow = {
                            WearSyncManager.launchDrain(applicationContext, force = true)
                        },
                    )
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        WearStore.refreshBattery(this)
        WearChunkQueue.refreshState(this)
        WearSyncManager.launchBroadcastState(applicationContext)
        WearSyncManager.launchDrain(applicationContext)
        if (showCodecScreen.value) {
            WearCodecBridge.launchSyncAgents(applicationContext)
        }
    }

    override fun onStop() {
        super.onStop()
        if (showCodecScreen.value) {
            WearCodecBridge.onCodecScreenClosed(applicationContext)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        applyLaunchIntent(intent)
    }

    private fun applyLaunchIntent(launchIntent: Intent?) {
        if (launchIntent == null) return
        val agentId = launchIntent.getStringExtra(EXTRA_AGENT_ID)?.trim().orEmpty()
        val approvalId = launchIntent.getStringExtra(EXTRA_APPROVAL_ID)?.trim().orEmpty()
        if (agentId.isNotEmpty()) {
            WearCodecStore.selectAgent(applicationContext, agentId)
        }
        if (approvalId.isNotEmpty()) {
            WearCodecStore.focusApproval(approvalId)
        }
        if (launchIntent.getBooleanExtra(EXTRA_OPEN_CODEC, false) || approvalId.isNotEmpty()) {
            showCodecScreen.value = true
            WearCodecBridge.launchSyncAgents(applicationContext)
        } else if (launchIntent.getBooleanExtra(EXTRA_AUTO_START, false)) {
            showCodecScreen.value = false
            ensureMicAndStart()
        }
    }

    private fun hasMicPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    private fun ensureMicAndStart() {
        val needed = mutableListOf<String>()
        if (!hasMicPermission()) needed += Manifest.permission.RECORD_AUDIO
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            needed += Manifest.permission.POST_NOTIFICATIONS
        }
        if (needed.isEmpty()) {
            WearRecorderService.start(this)
        } else {
            startAfterPermission = true
            permissionLauncher.launch(needed.toTypedArray())
        }
    }

    private fun ensureMicAndStartCodecPtt() {
        if (hasMicPermission()) {
            WearCodecBridge.startPushToTalk(applicationContext)
        } else {
            startCodecPttAfterPermission = true
            permissionLauncher.launch(arrayOf(Manifest.permission.RECORD_AUDIO))
        }
    }

    companion object {
        const val EXTRA_AUTO_START = "dev.remind.wear.EXTRA_AUTO_START"
        const val EXTRA_OPEN_CODEC = "dev.remind.wear.EXTRA_OPEN_CODEC"
        const val EXTRA_AGENT_ID = "dev.remind.wear.EXTRA_AGENT_ID"
        const val EXTRA_APPROVAL_ID = "dev.remind.wear.EXTRA_APPROVAL_ID"
        const val EXTRA_RING_ID = "dev.remind.wear.EXTRA_RING_ID"
    }
}

@Composable
private fun RemindWatchScreen(
    state: WearUiState,
    activeAgentName: String?,
    pendingApprovalsCount: Int,
    hasIncomingRing: Boolean,
    onOpenCodec: () -> Unit,
    onToggleRecord: () -> Unit,
    onToggleChargingOnly: (Boolean) -> Unit,
    onToggleVad: (Boolean) -> Unit,
    onSyncNow: () -> Unit,
) {
    val listState = rememberScalingLazyListState()
    var nowMs by remember { mutableLongStateOf(System.currentTimeMillis()) }

    LaunchedEffect(state.isRecording) {
        while (state.isRecording) {
            nowMs = System.currentTimeMillis()
            delay(1_000L)
        }
    }

    Scaffold(
        timeText = { TimeText() },
        positionIndicator = { PositionIndicator(scalingLazyListState = listState) },
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.verticalGradient(
                    colors = listOf(Color(0xFF1D1344), Surface0, Surface0),
                ),
            ),
    ) {
        ScalingLazyColumn(
            state = listState,
            modifier = Modifier.fillMaxSize(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item {
                Text(
                    text = "reMIND",
                    color = TextPrimary,
                    fontSize = 15.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = 1.2.sp,
                )
            }

            item {
                RecordRingButton(
                    isRecording = state.isRecording,
                    voiceDetected = state.voiceDetected,
                    vadEnabled = state.vadEnabled,
                    elapsedSec = if (state.isRecording && state.startedAtMs > 0L) {
                        ((nowMs - state.startedAtMs) / 1000L).coerceAtLeast(0L)
                    } else {
                        0L
                    },
                    onClick = onToggleRecord,
                )
            }

            item {
                val statusLine = when {
                    state.lastError != null -> state.lastError
                    state.isSyncing -> "Syncing to phone..."
                    state.isRecording && state.vadEnabled && state.pieceActive -> "Voice captured"
                    state.isRecording && state.vadEnabled -> "Listening (VAD idle)"
                    state.isRecording -> "Recording continuous"
                    state.queuedChunks > 0 && state.uploadOnlyOnCharger && !state.isCharging ->
                        "${state.queuedChunks} queued · waiting for charger"
                    state.queuedChunks > 0 ->
                        "${state.queuedChunks} queued · ${formatBytes(state.queuedBytes)}"
                    state.phoneConnected -> "Linked · ${state.phoneName.ifEmpty { "Phone" }}"
                    else -> "Offline buffer ready"
                }
                Text(
                    text = statusLine,
                    color = when {
                        state.lastError != null -> HermesOrange
                        state.isRecording && state.voiceDetected -> CyberCyan
                        state.phoneConnected -> CyberCyan
                        else -> TextSecondary
                    },
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(horizontal = 12.dp),
                )
            }

            item {
                val codecAttention = pendingApprovalsCount > 0 || hasIncomingRing
                val codecAccent = if (codecAttention) HermesOrange else CodecGreen
                val codecSubtitle = when {
                    pendingApprovalsCount == 1 -> "1 approval waiting"
                    pendingApprovalsCount > 1 -> "$pendingApprovalsCount approvals waiting"
                    hasIncomingRing -> "Incoming call"
                    else -> activeAgentName?.ifBlank { null } ?: "Ask Agent"
                }
                Chip(
                    onClick = onOpenCodec,
                    label = {
                        Text(
                            text = if (pendingApprovalsCount > 0) "CODEC · APPROVE" else "CODEC",
                            color = codecAccent,
                            fontSize = 12.sp,
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Bold,
                            letterSpacing = 1.sp,
                        )
                    },
                    secondaryLabel = {
                        Text(
                            text = codecSubtitle,
                            color = if (codecAttention) TextPrimary else TextSecondary,
                            fontSize = 10.sp,
                        )
                    },
                    colors = ChipDefaults.chipColors(backgroundColor = Color(0xFF081A13)),
                    modifier = Modifier
                        .fillMaxWidth(0.88f)
                        .border(1.dp, codecAccent.copy(alpha = 0.75f), RoundedCornerShape(24.dp)),
                )
            }

            if (state.queuedChunks > 0) {
                item {
                    Chip(
                        onClick = onSyncNow,
                        enabled = !state.isSyncing,
                        label = {
                            Text(
                                text = if (state.isSyncing) "Syncing..." else "Sync now (${state.queuedChunks})",
                                color = TextPrimary,
                                fontSize = 12.sp,
                            )
                        },
                        colors = ChipDefaults.chipColors(backgroundColor = Surface1),
                        modifier = Modifier
                            .fillMaxWidth(0.88f)
                            .border(1.dp, CyberCyan.copy(alpha = 0.5f), RoundedCornerShape(24.dp)),
                    )
                }
            }

            item {
                ToggleChip(
                    checked = state.uploadOnlyOnCharger,
                    onCheckedChange = onToggleChargingOnly,
                    label = {
                        Text(
                            text = "Upload on charger",
                            color = TextPrimary,
                            fontSize = 12.sp,
                        )
                    },
                    secondaryLabel = {
                        Text(
                            text = if (state.uploadOnlyOnCharger) "Saves BT battery" else "Sync immediately",
                            color = TextSecondary,
                            fontSize = 10.sp,
                        )
                    },
                    toggleControl = { Switch(checked = state.uploadOnlyOnCharger) },
                    colors = ToggleChipDefaults.toggleChipColors(
                        checkedStartBackgroundColor = Surface1,
                        checkedEndBackgroundColor = Color(0xFF241B4D),
                        uncheckedStartBackgroundColor = Surface1,
                        uncheckedEndBackgroundColor = Surface1,
                    ),
                    modifier = Modifier.fillMaxWidth(0.92f),
                )
            }

            item {
                ToggleChip(
                    checked = state.vadEnabled,
                    onCheckedChange = onToggleVad,
                    label = {
                        Text(
                            text = "Silero VAD gate",
                            color = TextPrimary,
                            fontSize = 12.sp,
                        )
                    },
                    secondaryLabel = {
                        Text(
                            text = if (state.vadEnabled) "Skips silence" else "Continuous",
                            color = TextSecondary,
                            fontSize = 10.sp,
                        )
                    },
                    toggleControl = { Switch(checked = state.vadEnabled) },
                    colors = ToggleChipDefaults.toggleChipColors(
                        checkedStartBackgroundColor = Surface1,
                        checkedEndBackgroundColor = Color(0xFF241B4D),
                        uncheckedStartBackgroundColor = Surface1,
                        uncheckedEndBackgroundColor = Surface1,
                    ),
                    modifier = Modifier.fillMaxWidth(0.92f),
                )
            }
        }
    }
}

@Composable
private fun RecordRingButton(
    isRecording: Boolean,
    voiceDetected: Boolean,
    vadEnabled: Boolean,
    elapsedSec: Long,
    onClick: () -> Unit,
) {
    val borderBrush = if (isRecording) {
        Brush.sweepGradient(listOf(HermesOrange, DuskMagenta, CyberCyan, HermesOrange))
    } else {
        Brush.linearGradient(listOf(HermesOrange.copy(alpha = 0.8f), BorderGlow))
    }

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
            .size(96.dp)
            .clip(CircleShape)
            .background(Surface1)
            .border(width = if (isRecording) 3.dp else 2.dp, brush = borderBrush, shape = CircleShape)
            .clickable(onClick = onClick),
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            if (isRecording) {
                Box(
                    modifier = Modifier
                        .size(22.dp)
                        .clip(RoundedCornerShape(5.dp))
                        .background(HermesOrange),
                )
                Spacer(modifier = Modifier.height(6.dp))
                Text(
                    text = formatElapsed(elapsedSec),
                    color = if (voiceDetected || !vadEnabled) CyberCyan else TextPrimary,
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Medium,
                )
            } else {
                Box(
                    modifier = Modifier
                        .size(28.dp)
                        .clip(CircleShape)
                        .background(HermesOrange),
                )
                Spacer(modifier = Modifier.height(4.dp))
                Text(
                    text = "REC",
                    color = TextSecondary,
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    letterSpacing = 1.sp,
                )
            }
        }
    }
}

private fun formatElapsed(totalSec: Long): String {
    val mins = totalSec / 60L
    val secs = totalSec % 60L
    return "%02d:%02d".format(mins, secs)
}

private fun formatBytes(bytes: Long): String = when {
    bytes >= 1024L * 1024L -> "%.1f MB".format(bytes / (1024.0 * 1024.0))
    bytes >= 1024L -> "${bytes / 1024L} KB"
    else -> "$bytes B"
}
