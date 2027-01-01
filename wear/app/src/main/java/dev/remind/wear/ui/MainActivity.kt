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
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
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
import dev.remind.wear.sync.CodecApprovalParser
import dev.remind.wear.sync.WearChunkQueue
import dev.remind.wear.sync.WearCodecBridge
import dev.remind.wear.sync.WearCodecStore
import dev.remind.wear.sync.WearPortraitCache
import dev.remind.wear.sync.WearSyncManager
import kotlinx.coroutines.delay
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        }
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

                LaunchedEffect(codecOpen) {
                    WearCodecBridge.setCodecScreenOpen(codecOpen)
                }

                LaunchedEffect(codecOpen, codecState.activeAgent?.id) {
                    if (codecOpen) {
                        WearCodecBridge.launchWarmAgent(applicationContext, codecState.activeAgent?.id)
                    }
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
                        onInterruptAndListen = {
                            WearCodecBridge.interruptAndListen(applicationContext)
                        },
                        onCancelTurn = {
                            WearCodecBridge.cancelActiveTurn(applicationContext)
                        },
                        onDetachTurn = {
                            WearCodecBridge.detachActiveTurn(applicationContext)
                        },
                        onScreenClosed = {
                            WearCodecBridge.setCodecScreenOpen(false)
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
                            WearCodecBridge.setCodecScreenOpen(false)
                            WearCodecBridge.onCodecScreenClosed(applicationContext)
                            showCodecScreen.value = false
                        },
                    )
                } else {
                    RemindWatchScreen(
                        state = state,
                        activeAgentId = codecState.activeAgent?.id,
                        activeAgentName = codecState.activeAgent?.label,
                        avatarRevision = codecState.avatarRevision,
                        pendingApprovalsCount = codecState.pendingApprovals.size,
                        hasIncomingRing = codecState.activeRing != null,
                        onOpenCodec = {
                            ensureNotificationPermissionIfNeeded()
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
            WearCodecBridge.setCodecScreenOpen(true)
            WearCodecBridge.launchSyncAgents(applicationContext)
        }
    }

    override fun onStop() {
        super.onStop()
        if (showCodecScreen.value) {
            WearCodecBridge.setCodecScreenOpen(false)
            WearCodecBridge.onCodecScreenClosed(applicationContext)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        applyLaunchIntent(intent)
    }

    private fun applyLaunchIntent(launchIntent: Intent?) {
        if (launchIntent == null) return
        val agentId = launchIntent.getStringExtra(EXTRA_AGENT_ID)?.trim().orEmpty()
        val approvalId = launchIntent.getStringExtra(EXTRA_APPROVAL_ID)?.trim().orEmpty()
        val ringJson = launchIntent.getStringExtra(EXTRA_RING_JSON)?.trim().orEmpty()
        val autoAnswer = launchIntent.getBooleanExtra(EXTRA_AUTO_ANSWER, false)
        val restoredRing = if (ringJson.isNotEmpty()) {
            CodecApprovalParser.parseRingJson(ringJson)?.also {
                WearCodecStore.restoreRingIfMissing(applicationContext, it)
            }
        } else {
            null
        }
        if (agentId.isNotEmpty()) {
            WearCodecStore.selectAgent(applicationContext, agentId)
        }
        if (approvalId.isNotEmpty()) {
            WearCodecStore.focusApproval(approvalId)
        }
        if (launchIntent.getBooleanExtra(EXTRA_OPEN_CODEC, false) || approvalId.isNotEmpty() || restoredRing != null) {
            showCodecScreen.value = true
            WearCodecBridge.setCodecScreenOpen(true)
            WearCodecBridge.launchSyncAgents(applicationContext)
            val targetRing = WearCodecStore.state.value.activeRing ?: restoredRing
            if (autoAnswer && targetRing != null && targetRing.isCallbackReady) {
                WearCodecBridge.answerCallbackRing(applicationContext, targetRing)
            }
        } else if (launchIntent.getBooleanExtra(EXTRA_AUTO_START, false)) {
            showCodecScreen.value = false
            ensureMicAndStart()
        }
    }

    private fun ensureNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            permissionLauncher.launch(arrayOf(Manifest.permission.POST_NOTIFICATIONS))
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
        const val EXTRA_RING_JSON = "dev.remind.wear.EXTRA_RING_JSON"
        const val EXTRA_AUTO_ANSWER = "dev.remind.wear.EXTRA_AUTO_ANSWER"
    }
}

@Composable
private fun RemindWatchScreen(
    state: WearUiState,
    activeAgentId: String?,
    activeAgentName: String?,
    avatarRevision: Int,
    pendingApprovalsCount: Int,
    hasIncomingRing: Boolean,
    onOpenCodec: () -> Unit,
    onToggleRecord: () -> Unit,
    onToggleChargingOnly: (Boolean) -> Unit,
    onToggleVad: (Boolean) -> Unit,
    onSyncNow: () -> Unit,
) {
    val context = LocalContext.current
    val listState = rememberScalingLazyListState()
    var nowMs by remember { mutableLongStateOf(System.currentTimeMillis()) }

    val agentBitmap = remember(activeAgentId, avatarRevision) {
        activeAgentId?.let { WearPortraitCache.loadBitmap(context, it) }
    }

    LaunchedEffect(state.isRecording) {
        while (state.isRecording) {
            nowMs = System.currentTimeMillis()
            delay(1_000L)
        }
    }

    val cardBg = Color(0xFF0E1412)
    val cardBorder = Color(0xFF1F2D28)

    Scaffold(
        timeText = { TimeText() },
        positionIndicator = { PositionIndicator(scalingLazyListState = listState) },
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(
                        if (state.isRecording) Color(0xFF22130D) else Color(0xFF0A1D16),
                        Color.Black,
                        Color.Black,
                    ),
                ),
            ),
    ) {
        ScalingLazyColumn(
            state = listState,
            modifier = Modifier.fillMaxSize(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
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
                    state.isSyncing -> "Syncing..."
                    state.isRecording && state.vadEnabled && state.pieceActive -> "Voice active"
                    state.isRecording && state.vadEnabled -> "Ambient VAD ready"
                    state.isRecording -> "Capturing audio"
                    state.queuedChunks > 0 && state.uploadOnlyOnCharger && !state.isCharging ->
                        "${state.queuedChunks} queued · charger"
                    state.queuedChunks > 0 ->
                        "${state.queuedChunks} queued · ${formatBytes(state.queuedBytes)}"
                    state.phoneConnected -> "Linked"
                    else -> "Offline buffer"
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center,
                    modifier = Modifier.padding(horizontal = 16.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(6.dp)
                            .clip(CircleShape)
                            .background(
                                when {
                                    state.lastError != null -> HermesOrange
                                    state.isRecording && state.voiceDetected -> CyberCyan
                                    state.isRecording -> HermesOrange
                                    state.phoneConnected -> CodecGreen
                                    else -> TextSecondary
                                },
                            ),
                    )
                    Spacer(modifier = Modifier.width(6.dp))
                    Text(
                        text = statusLine,
                        color = TextSecondary,
                        fontSize = 10.5.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }

            item {
                val codecAttention = pendingApprovalsCount > 0 || hasIncomingRing
                val codecAccent = if (codecAttention) HermesOrange else CodecGreen
                val agentLabel = activeAgentName?.ifBlank { null } ?: "Ask Agent"
                val subLabel = when {
                    pendingApprovalsCount == 1 -> "1 approval waiting"
                    pendingApprovalsCount > 1 -> "$pendingApprovalsCount approvals"
                    hasIncomingRing -> "Incoming callback"
                    else -> "Voice call"
                }

                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier
                        .fillMaxWidth(0.84f)
                        .clip(RoundedCornerShape(26.dp))
                        .background(cardBg)
                        .border(
                            width = if (codecAttention) 1.5.dp else 1.dp,
                            color = if (codecAttention) codecAccent else codecAccent.copy(alpha = 0.45f),
                            shape = RoundedCornerShape(26.dp),
                        )
                        .clickable(onClick = onOpenCodec)
                        .padding(start = 8.dp, end = 12.dp, top = 7.dp, bottom = 7.dp),
                ) {
                    Box(
                        contentAlignment = Alignment.Center,
                        modifier = Modifier
                            .size(34.dp)
                            .clip(CircleShape)
                            .background(Color(0xFF15241E))
                            .border(1.dp, codecAccent.copy(alpha = 0.7f), CircleShape),
                    ) {
                        if (agentBitmap != null && !agentBitmap.isRecycled) {
                            Canvas(modifier = Modifier.fillMaxSize()) {
                                val img = agentBitmap.asImageBitmap()
                                val side = minOf(img.width, img.height)
                                val srcX = (img.width - side) / 2
                                val srcY = (img.height - side) / 2
                                val dstSide = minOf(size.width, size.height).roundToInt().coerceAtLeast(1)
                                drawImage(
                                    image = img,
                                    srcOffset = IntOffset(srcX, srcY),
                                    srcSize = IntSize(side, side),
                                    dstOffset = IntOffset.Zero,
                                    dstSize = IntSize(dstSide, dstSide),
                                )
                            }
                        } else {
                            Text(
                                text = agentLabel.take(2).uppercase(),
                                color = codecAccent,
                                fontSize = 11.sp,
                                fontFamily = FontFamily.Monospace,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }

                    Spacer(modifier = Modifier.width(10.dp))

                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = agentLabel,
                            color = TextPrimary,
                            fontSize = 12.5.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            text = subLabel,
                            color = if (codecAttention) codecAccent else TextSecondary,
                            fontSize = 10.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }

                    Text(
                        text = "›",
                        color = codecAccent,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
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
                                fontSize = 11.5.sp,
                            )
                        },
                        colors = ChipDefaults.chipColors(backgroundColor = cardBg),
                        modifier = Modifier
                            .fillMaxWidth(0.84f)
                            .border(1.dp, CyberCyan.copy(alpha = 0.45f), RoundedCornerShape(24.dp)),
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
                            fontSize = 11.5.sp,
                        )
                    },
                    secondaryLabel = {
                        Text(
                            text = if (state.uploadOnlyOnCharger) "Saves battery" else "Sync immediately",
                            color = TextSecondary,
                            fontSize = 9.5.sp,
                        )
                    },
                    toggleControl = { Switch(checked = state.uploadOnlyOnCharger) },
                    colors = ToggleChipDefaults.toggleChipColors(
                        checkedStartBackgroundColor = cardBg,
                        checkedEndBackgroundColor = Color(0xFF10221C),
                        uncheckedStartBackgroundColor = cardBg,
                        uncheckedEndBackgroundColor = cardBg,
                    ),
                    modifier = Modifier
                        .fillMaxWidth(0.88f)
                        .border(1.dp, cardBorder, RoundedCornerShape(24.dp)),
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
                            fontSize = 11.5.sp,
                        )
                    },
                    secondaryLabel = {
                        Text(
                            text = if (state.vadEnabled) "Skips silence" else "Continuous",
                            color = TextSecondary,
                            fontSize = 9.5.sp,
                        )
                    },
                    toggleControl = { Switch(checked = state.vadEnabled) },
                    colors = ToggleChipDefaults.toggleChipColors(
                        checkedStartBackgroundColor = cardBg,
                        checkedEndBackgroundColor = Color(0xFF10221C),
                        uncheckedStartBackgroundColor = cardBg,
                        uncheckedEndBackgroundColor = cardBg,
                    ),
                    modifier = Modifier
                        .fillMaxWidth(0.88f)
                        .border(1.dp, cardBorder, RoundedCornerShape(24.dp)),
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
    val infiniteTransition = rememberInfiniteTransition(label = "rec_dial")
    val sweepAngle by infiniteTransition.animateFloat(
        initialValue = 0f,
        targetValue = 360f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 2_400, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "rec_sweep",
    )

    val dialAccent = when {
        isRecording && (voiceDetected || !vadEnabled) -> CyberCyan
        isRecording -> HermesOrange
        else -> HermesOrange
    }

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
            .size(104.dp)
            .clip(CircleShape)
            .background(Color(0xFF0B0F0E))
            .clickable(onClick = onClick),
    ) {
        Canvas(modifier = Modifier.fillMaxSize()) {
            val center = Offset(size.width / 2f, size.height / 2f)
            val outerR = (minOf(size.width, size.height) / 2f) - 2.dp.toPx()
            val tickCount = 24
            for (i in 0 until tickCount) {
                val angle = (i.toFloat() / tickCount) * 2f * PI.toFloat()
                val major = i % 6 == 0
                val innerR = outerR - if (major) 6.dp.toPx() else 3.5.dp.toPx()
                drawLine(
                    color = if (isRecording) {
                        dialAccent.copy(alpha = if (major) 0.7f else 0.28f)
                    } else {
                        Color(0xFF2B3A35)
                    },
                    start = Offset(center.x + cos(angle) * innerR, center.y + sin(angle) * innerR),
                    end = Offset(center.x + cos(angle) * outerR, center.y + sin(angle) * outerR),
                    strokeWidth = if (major) 1.6.dp.toPx() else 1.dp.toPx(),
                    cap = StrokeCap.Round,
                )
            }

            val ringR = outerR - 9.dp.toPx()
            drawCircle(
                color = if (isRecording) dialAccent.copy(alpha = 0.24f) else Color(0xFF1F2B27),
                radius = ringR,
                center = center,
                style = Stroke(width = 2.dp.toPx()),
            )
            if (isRecording) {
                drawArc(
                    color = dialAccent,
                    startAngle = sweepAngle,
                    sweepAngle = 115f,
                    useCenter = false,
                    topLeft = Offset(center.x - ringR, center.y - ringR),
                    size = Size(ringR * 2f, ringR * 2f),
                    style = Stroke(width = 2.5.dp.toPx(), cap = StrokeCap.Round),
                )
            }
        }

        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            if (isRecording) {
                Box(
                    modifier = Modifier
                        .size(18.dp)
                        .clip(RoundedCornerShape(4.dp))
                        .background(HermesOrange),
                )
                Spacer(modifier = Modifier.height(6.dp))
                Text(
                    text = formatElapsed(elapsedSec),
                    color = if (voiceDetected || !vadEnabled) CyberCyan else TextPrimary,
                    fontSize = 11.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.SemiBold,
                )
            } else {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .size(30.dp)
                        .clip(CircleShape)
                        .background(HermesOrange.copy(alpha = 0.18f))
                        .border(1.5.dp, HermesOrange, CircleShape),
                ) {
                    Box(
                        modifier = Modifier
                            .size(12.dp)
                            .clip(CircleShape)
                            .background(HermesOrange),
                    )
                }
                Spacer(modifier = Modifier.height(6.dp))
                Text(
                    text = "CAPTURE",
                    color = TextSecondary,
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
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
