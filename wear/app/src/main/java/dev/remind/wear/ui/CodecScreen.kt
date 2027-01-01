package dev.remind.wear.ui

import android.graphics.Bitmap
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
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.rotary.onRotaryScrollEvent
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text
import dev.remind.wear.sync.CodecApprovalItem
import dev.remind.wear.sync.CodecCaptionPaginator
import dev.remind.wear.sync.CodecInputMode
import dev.remind.wear.sync.CodecRingAlert
import dev.remind.wear.sync.CodecTurnState
import dev.remind.wear.sync.CodecUiState
import dev.remind.wear.sync.WearPortraitCache
import dev.remind.wear.sync.WristApprovalDecision
import kotlinx.coroutines.delay
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.roundToInt
import kotlin.math.sin

private val CodecBg = Color(0xFF000000)
private val CodecSurface = Color(0xFF0E1513)
private val CodecHairline = Color(0xFF21312C)
private val CodecEmerald = Color(0xFF28F5A0)
private val CodecCyan = Color(0xFF38E8FF)
private val CodecAmber = Color(0xFFFFB74D)
private val CodecCoral = Color(0xFFFF5A5F)
private val CodecText = Color(0xFFF1F7F4)
private val CodecTextDim = Color(0xFF8CA39A)

@Composable
fun CodecScreen(
    state: CodecUiState,
    phoneConnected: Boolean,
    onStepAgent: (Int) -> Unit,
    onToggleInputMode: () -> Unit = {},
    onStartPushToTalk: () -> Unit,
    onFinishPushToTalk: () -> Unit,
    onInterruptAndListen: () -> Unit = onStartPushToTalk,
    onCancelTurn: () -> Unit,
    onDetachTurn: () -> Unit = {},
    onScreenClosed: () -> Unit = onCancelTurn,
    onRefreshAgents: () -> Unit,
    onApprovalDecision: (String, WristApprovalDecision) -> Unit = { _, _ -> },
    onAckRing: (String, Boolean) -> Unit = { _, _ -> },
    onAnswerCallbackRing: (CodecRingAlert) -> Unit = {},
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val isRound = LocalConfiguration.current.isScreenRound
    val focusRequester = remember { FocusRequester() }
    var rotaryAccum by remember { mutableFloatStateOf(0f) }
    var dragAccum by remember { mutableFloatStateOf(0f) }
    var elapsedSec by remember { mutableLongStateOf(0L) }

    LaunchedEffect(Unit) {
        focusRequester.requestFocus()
        onRefreshAgents()
    }

    DisposableEffect(Unit) {
        onDispose {
            onScreenClosed()
        }
    }

    LaunchedEffect(state.turnState, state.listeningStartedAtMs) {
        if (state.turnState == CodecTurnState.LISTENING && state.listeningStartedAtMs > 0L) {
            while (true) {
                elapsedSec = ((System.currentTimeMillis() - state.listeningStartedAtMs) / 1_000L)
                    .coerceAtLeast(0L)
                delay(250L)
            }
        } else {
            elapsedSec = 0L
        }
    }

    val activeAgent = state.activeAgent
    val portraitBitmap: Bitmap? = remember(activeAgent?.id, state.avatarRevision) {
        activeAgent?.let { WearPortraitCache.loadBitmap(context, it.id) }
    }

    val infiniteTransition = rememberInfiniteTransition(label = "codec_pulse")
    val pulsePhase by infiniteTransition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 1_500, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "pulse_phase",
    )

    val accentColor = when (state.turnState) {
        CodecTurnState.IDLE -> CodecEmerald
        CodecTurnState.CONNECTING -> CodecCyan
        CodecTurnState.LISTENING -> CodecCyan
        CodecTurnState.THINKING -> CodecAmber
        CodecTurnState.SPEAKING -> CodecEmerald
        CodecTurnState.ERROR -> CodecCoral
    }

    val haloColor = when (state.turnState) {
        CodecTurnState.IDLE -> Color(0xFF0A241A)
        CodecTurnState.CONNECTING, CodecTurnState.LISTENING -> Color(0xFF07232B)
        CodecTurnState.THINKING -> Color(0xFF261A07)
        CodecTurnState.SPEAKING -> Color(0xFF08291B)
        CodecTurnState.ERROR -> Color(0xFF260A0D)
    }

    val activeApproval = state.activeApproval
    val activeRing = state.activeRing

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(haloColor, CodecBg, CodecBg),
                ),
            )
            .focusRequester(focusRequester)
            .onRotaryScrollEvent { event ->
                if (activeApproval == null && activeRing == null && !state.isTurnActive && state.agents.size > 1) {
                    rotaryAccum += event.verticalScrollPixels
                    if (abs(rotaryAccum) >= 48f) {
                        onStepAgent(if (rotaryAccum > 0f) 1 else -1)
                        rotaryAccum = 0f
                    }
                    true
                } else {
                    false
                }
            }
            .focusable()
            .pointerInput(activeApproval?.id, activeRing?.id, state.isTurnActive, state.agents.size) {
                detectHorizontalDragGestures(
                    onDragStart = { dragAccum = 0f },
                    onHorizontalDrag = { _, dragAmount -> dragAccum += dragAmount },
                    onDragEnd = {
                        if (activeApproval == null && activeRing == null && !state.isTurnActive && state.agents.size > 1 && abs(dragAccum) >= 36f) {
                            onStepAgent(if (dragAccum < 0f) 1 else -1)
                        }
                        dragAccum = 0f
                    },
                )
            },
    ) {
        if (activeApproval != null) {
            CodecApprovalCard(
                approval = activeApproval,
                pendingCount = state.pendingApprovals.size,
                statusMessage = state.approvalStatusMessage,
                isRound = isRound,
                onAllowOnce = { onApprovalDecision(activeApproval.id, WristApprovalDecision.ALLOW_ONCE) },
                onDeny = { onApprovalDecision(activeApproval.id, WristApprovalDecision.DENY) },
                onBack = onBack,
            )
            return@Box
        }

        if (activeRing != null) {
            CodecIncomingRingCard(
                ring = activeRing,
                bitmap = portraitBitmap,
                pulsePhase = pulsePhase,
                isRound = isRound,
                onReply = {
                    if (activeRing.isCallbackReady) {
                        onAnswerCallbackRing(activeRing)
                    } else {
                        onAckRing(activeRing.id, false)
                        onStartPushToTalk()
                    }
                },
                onDismiss = { onAckRing(activeRing.id, true) },
            )
            return@Box
        }

        val topPad = if (isRound) 14.dp else 8.dp
        val bottomPad = if (isRound) 16.dp else 10.dp
        val sidePad = if (isRound) 16.dp else 10.dp

        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(top = topPad, bottom = bottomPad, start = sidePad, end = sidePad),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.SpaceBetween,
        ) {
            // Compact top bar strictly inside the top safe chord on round faces.
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.Center,
            ) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .size(24.dp)
                        .clip(CircleShape)
                        .background(CodecSurface)
                        .border(1.dp, CodecHairline, CircleShape)
                        .clickable(onClick = onBack),
                ) {
                    Text(
                        text = "×",
                        color = CodecTextDim,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
                Spacer(modifier = Modifier.width(8.dp))
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .height(24.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .background(CodecSurface)
                        .border(
                            width = 1.dp,
                            color = if (state.inputMode == CodecInputMode.HANDS_FREE_VAD) {
                                CodecCyan.copy(alpha = 0.65f)
                            } else {
                                CodecEmerald.copy(alpha = 0.65f)
                            },
                            shape = RoundedCornerShape(12.dp),
                        )
                        .clickable(enabled = !state.isTurnActive, onClick = onToggleInputMode)
                        .padding(horizontal = 10.dp),
                ) {
                    Text(
                        text = state.inputMode.badgeLabel,
                        color = if (state.inputMode == CodecInputMode.HANDS_FREE_VAD) CodecCyan else CodecEmerald,
                        fontSize = 9.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 0.8.sp,
                    )
                }
            }

            // Center hero: aspect-true circular agent portrait with optional switcher arrows.
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.Center,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (state.agents.size > 1 && !state.isTurnActive) {
                    Box(
                        contentAlignment = Alignment.Center,
                        modifier = Modifier
                            .size(28.dp)
                            .clip(CircleShape)
                            .clickable { onStepAgent(-1) },
                    ) {
                        Text(
                            text = "‹",
                            color = CodecTextDim,
                            fontSize = 18.sp,
                            fontWeight = FontWeight.Light,
                        )
                    }
                    Spacer(modifier = Modifier.width(4.dp))
                }

                CodecCircularPortrait(
                    bitmap = portraitBitmap,
                    initials = activeAgent?.label?.take(2)?.uppercase() ?: "--",
                    turnState = state.turnState,
                    amplitude = state.amplitude,
                    pulsePhase = pulsePhase,
                    accentColor = accentColor,
                    diameter = 78.dp,
                )

                if (state.agents.size > 1 && !state.isTurnActive) {
                    Spacer(modifier = Modifier.width(4.dp))
                    Box(
                        contentAlignment = Alignment.Center,
                        modifier = Modifier
                            .size(28.dp)
                            .clip(CircleShape)
                            .clickable { onStepAgent(1) },
                    ) {
                        Text(
                            text = "›",
                            color = CodecTextDim,
                            fontSize = 18.sp,
                            fontWeight = FontWeight.Light,
                        )
                    }
                }
            }

            // Wide middle band: agent name, page dots, and clear 1-2 line status/caption.
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = if (isRound) 10.dp else 4.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.Center,
                ) {
                    Text(
                        text = activeAgent?.label ?: "No Agent",
                        color = CodecText,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (state.agents.size > 1) {
                        Spacer(modifier = Modifier.width(6.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                            for (i in state.agents.indices) {
                                Box(
                                    modifier = Modifier
                                        .size(if (i == state.selectedIndex) 5.dp else 4.dp)
                                        .clip(CircleShape)
                                        .background(
                                            if (i == state.selectedIndex) accentColor else CodecHairline,
                                        ),
                                )
                            }
                        }
                    }
                }
                Spacer(modifier = Modifier.height(2.dp))
                Text(
                    text = buildCodecCaptionLine(state, elapsedSec, phoneConnected),
                    color = when (state.turnState) {
                        CodecTurnState.ERROR -> CodecCoral
                        CodecTurnState.SPEAKING -> CodecEmerald
                        CodecTurnState.THINKING -> CodecAmber
                        CodecTurnState.LISTENING, CodecTurnState.CONNECTING -> CodecCyan
                        CodecTurnState.IDLE -> if (state.captionText.isNotEmpty()) CodecText else CodecTextDim
                    },
                    fontSize = 10.sp,
                    lineHeight = 12.sp,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }

            // Bottom action dock strictly within the round bottom safe chord.
            CodecActionDock(
                turnState = state.turnState,
                inputMode = state.inputMode,
                speechDetected = state.speechDetected,
                hasAgent = activeAgent != null,
                accentColor = accentColor,
                isRound = isRound,
                onStartPushToTalk = onStartPushToTalk,
                onFinishPushToTalk = onFinishPushToTalk,
                onInterruptAndListen = onInterruptAndListen,
                onCancelTurn = onCancelTurn,
                onDetachTurn = onDetachTurn,
                onRefreshAgents = onRefreshAgents,
            )
        }
    }
}

@Composable
internal fun CodecCircularPortrait(
    bitmap: Bitmap?,
    initials: String,
    turnState: CodecTurnState,
    amplitude: Float,
    pulsePhase: Float,
    accentColor: Color,
    diameter: Dp,
) {
    val ringPad = 7.dp
    val totalSize = diameter + ringPad * 2

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier.size(totalSize),
    ) {
        // Outer live state / audio-reactive ring
        Canvas(modifier = Modifier.fillMaxSize()) {
            val stroke = 2.dp.toPx()
            val radius = (minOf(size.width, size.height) - stroke) / 2f
            val center = Offset(size.width / 2f, size.height / 2f)

            // Base subtle track
            drawCircle(
                color = accentColor.copy(alpha = 0.22f),
                radius = radius,
                center = center,
                style = Stroke(width = stroke),
            )

            when (turnState) {
                CodecTurnState.LISTENING -> {
                    val pulse = 0.45f + 0.55f * ((sin(pulsePhase * 2f * PI.toFloat()) + 1f) * 0.5f)
                    val haloRadius = radius + (amplitude * 3.dp.toPx())
                    drawCircle(
                        color = accentColor.copy(alpha = (0.35f + amplitude * 0.55f).coerceIn(0f, 1f)),
                        radius = haloRadius.coerceAtMost(size.width / 2f),
                        center = center,
                        style = Stroke(width = (stroke * (1f + amplitude * 0.8f))),
                    )
                    drawCircle(
                        color = accentColor.copy(alpha = pulse),
                        radius = radius,
                        center = center,
                        style = Stroke(width = stroke),
                    )
                }
                CodecTurnState.CONNECTING, CodecTurnState.THINKING -> {
                    val startAngle = pulsePhase * 360f
                    drawArc(
                        color = accentColor,
                        startAngle = startAngle,
                        sweepAngle = 110f,
                        useCenter = false,
                        topLeft = Offset(center.x - radius, center.y - radius),
                        size = Size(radius * 2f, radius * 2f),
                        style = Stroke(width = stroke * 1.25f, cap = StrokeCap.Round),
                    )
                }
                CodecTurnState.SPEAKING -> {
                    val bars = 24
                    for (i in 0 until bars) {
                        val angle = (i.toFloat() / bars) * 2f * PI.toFloat()
                        val wave = ((sin((i * 0.7f) + pulsePhase * 4f * PI.toFloat()) + 1f) * 0.5f)
                        val len = (1.5.dp.toPx() + (amplitude * 3.dp.toPx() * wave))
                        val r0 = radius - 1.dp.toPx()
                        val r1 = (r0 + len).coerceAtMost(size.width / 2f)
                        drawLine(
                            color = accentColor.copy(alpha = 0.85f),
                            start = Offset(center.x + cos(angle) * r0, center.y + sin(angle) * r0),
                            end = Offset(center.x + cos(angle) * r1, center.y + sin(angle) * r1),
                            strokeWidth = 1.6.dp.toPx(),
                            cap = StrokeCap.Round,
                        )
                    }
                }
                CodecTurnState.ERROR -> {
                    drawCircle(
                        color = accentColor.copy(alpha = 0.8f),
                        radius = radius,
                        center = center,
                        style = Stroke(width = stroke),
                    )
                }
                CodecTurnState.IDLE -> Unit
            }
        }

        // Aspect-true center-cropped 1:1 circular avatar (never stretched).
        Box(
            contentAlignment = Alignment.Center,
            modifier = Modifier
                .size(diameter)
                .clip(CircleShape)
                .background(CodecSurface),
        ) {
            if (bitmap != null && !bitmap.isRecycled) {
                Canvas(modifier = Modifier.fillMaxSize()) {
                    val img = bitmap.asImageBitmap()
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
                    text = initials,
                    color = accentColor,
                    fontSize = 20.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
        }

        // Unmistakable state chip pinned cleanly at bottom edge of the portrait ring
        val stateLabel = when (turnState) {
            CodecTurnState.LISTENING -> "LISTENING"
            CodecTurnState.CONNECTING -> "LINKING"
            CodecTurnState.THINKING -> "THINKING"
            CodecTurnState.SPEAKING -> "SPEAKING"
            CodecTurnState.ERROR -> "ERROR"
            CodecTurnState.IDLE -> null
        }
        if (stateLabel != null) {
            Box(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .clip(RoundedCornerShape(8.dp))
                    .background(Color.Black.copy(alpha = 0.88f))
                    .border(1.dp, accentColor.copy(alpha = 0.85f), RoundedCornerShape(8.dp))
                    .padding(horizontal = 6.dp, vertical = 1.dp),
            ) {
                Text(
                    text = stateLabel,
                    color = accentColor,
                    fontSize = 7.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.7.sp,
                )
            }
        }
    }
}

@Composable
private fun CodecActionDock(
    turnState: CodecTurnState,
    inputMode: CodecInputMode,
    speechDetected: Boolean,
    hasAgent: Boolean,
    accentColor: Color,
    isRound: Boolean,
    onStartPushToTalk: () -> Unit,
    onFinishPushToTalk: () -> Unit,
    onInterruptAndListen: () -> Unit,
    onCancelTurn: () -> Unit,
    onDetachTurn: () -> Unit,
    onRefreshAgents: () -> Unit,
) {
    val dockWidthFraction = if (isRound) 0.64f else 0.84f

    if (!hasAgent) {
        Box(
            contentAlignment = Alignment.Center,
            modifier = Modifier
                .fillMaxWidth(dockWidthFraction)
                .height(34.dp)
                .clip(RoundedCornerShape(17.dp))
                .background(CodecSurface)
                .border(1.dp, CodecHairline, RoundedCornerShape(17.dp))
                .clickable(onClick = onRefreshAgents),
        ) {
            Text(
                text = "SYNC",
                color = CodecText,
                fontSize = 10.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
                letterSpacing = 1.sp,
            )
        }
        return
    }

    when (turnState) {
        CodecTurnState.THINKING, CodecTurnState.CONNECTING -> {
            Row(
                modifier = Modifier.fillMaxWidth(dockWidthFraction),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .weight(1f)
                        .height(34.dp)
                        .clip(RoundedCornerShape(17.dp))
                        .background(CodecCyan.copy(alpha = 0.16f))
                        .border(1.2.dp, CodecCyan, RoundedCornerShape(17.dp))
                        .clickable(onClick = onDetachTurn),
                ) {
                    Text(
                        text = "RING ME",
                        color = CodecCyan,
                        fontSize = 9.5.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 0.6.sp,
                    )
                }
                EndCircleButton(onClick = onCancelTurn)
            }
        }

        CodecTurnState.SPEAKING -> {
            Row(
                modifier = Modifier.fillMaxWidth(dockWidthFraction),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .weight(1f)
                        .height(34.dp)
                        .clip(RoundedCornerShape(17.dp))
                        .background(CodecEmerald.copy(alpha = 0.16f))
                        .border(1.2.dp, CodecEmerald, RoundedCornerShape(17.dp))
                        .clickable(onClick = onInterruptAndListen),
                ) {
                    Text(
                        text = "SPEAK",
                        color = CodecEmerald,
                        fontSize = 9.5.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 0.6.sp,
                    )
                }
                EndCircleButton(onClick = onCancelTurn)
            }
        }

        CodecTurnState.LISTENING -> {
            if (inputMode == CodecInputMode.WALKIE_TALKIE) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .fillMaxWidth(dockWidthFraction)
                        .height(34.dp)
                        .clip(RoundedCornerShape(17.dp))
                        .background(CodecCyan.copy(alpha = 0.25f))
                        .border(1.5.dp, CodecCyan, RoundedCornerShape(17.dp))
                        .clickable(onClick = onFinishPushToTalk),
                ) {
                    Text(
                        text = "RELEASE",
                        color = CodecCyan,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 1.sp,
                    )
                }
            } else if (speechDetected) {
                Row(
                    modifier = Modifier.fillMaxWidth(dockWidthFraction),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(
                        contentAlignment = Alignment.Center,
                        modifier = Modifier
                            .weight(1f)
                            .height(34.dp)
                            .clip(RoundedCornerShape(17.dp))
                            .background(CodecCyan.copy(alpha = 0.22f))
                            .border(1.2.dp, CodecCyan, RoundedCornerShape(17.dp))
                            .clickable(onClick = onFinishPushToTalk),
                    ) {
                        Text(
                            text = "SEND",
                            color = CodecCyan,
                            fontSize = 10.sp,
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Bold,
                            letterSpacing = 0.8.sp,
                        )
                    }
                    EndCircleButton(onClick = onCancelTurn)
                }
            } else {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .fillMaxWidth(dockWidthFraction)
                        .height(34.dp)
                        .clip(RoundedCornerShape(17.dp))
                        .background(CodecCoral.copy(alpha = 0.16f))
                        .border(1.2.dp, CodecCoral.copy(alpha = 0.85f), RoundedCornerShape(17.dp))
                        .clickable(onClick = onCancelTurn),
                ) {
                    Text(
                        text = "END CALL",
                        color = CodecCoral,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 0.9.sp,
                    )
                }
            }
        }

        CodecTurnState.IDLE, CodecTurnState.ERROR -> {
            val label = if (inputMode == CodecInputMode.WALKIE_TALKIE) "HOLD" else "CALL"
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .fillMaxWidth(dockWidthFraction)
                    .height(36.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(CodecEmerald.copy(alpha = 0.18f))
                    .border(1.5.dp, CodecEmerald, RoundedCornerShape(18.dp))
                    .pointerInput(inputMode) {
                        detectTapGestures(
                            onPress = {
                                if (inputMode == CodecInputMode.WALKIE_TALKIE) {
                                    onStartPushToTalk()
                                    tryAwaitRelease()
                                    onFinishPushToTalk()
                                } else {
                                    tryAwaitRelease()
                                    onStartPushToTalk()
                                }
                            },
                        )
                    },
            ) {
                Text(
                    text = label,
                    color = CodecEmerald,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 1.4.sp,
                )
            }
        }
    }
}

@Composable
private fun EndCircleButton(onClick: () -> Unit) {
    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
            .size(34.dp)
            .clip(CircleShape)
            .background(CodecCoral.copy(alpha = 0.18f))
            .border(1.2.dp, CodecCoral.copy(alpha = 0.85f), CircleShape)
            .clickable(onClick = onClick),
    ) {
        Text(
            text = "×",
            color = CodecCoral,
            fontSize = 15.sp,
            fontWeight = FontWeight.Bold,
        )
    }
}

private fun buildCodecCaptionLine(
    state: CodecUiState,
    elapsedSec: Long,
    phoneConnected: Boolean,
): String = when (state.turnState) {
    CodecTurnState.LISTENING -> when (state.inputMode) {
        CodecInputMode.HANDS_FREE_VAD -> if (state.speechDetected) {
            "Hearing you · 0:%02d".format(elapsedSec)
        } else {
            "Speak now..."
        }
        CodecInputMode.WALKIE_TALKIE -> "0:%02d · Release to send".format(elapsedSec)
    }
    CodecTurnState.CONNECTING -> state.statusText.ifEmpty { "Connecting..." }
    CodecTurnState.THINKING -> state.statusText.ifEmpty {
        state.transcript.ifEmpty { "Working on it..." }
    }
    CodecTurnState.SPEAKING -> if (state.captionText.isNotEmpty()) {
        CodecCaptionPaginator.pageForProgress(state.captionText, state.playbackProgress)
    } else {
        "Speaking..."
    }
    CodecTurnState.ERROR -> state.errorMessage ?: "Connection error"
    CodecTurnState.IDLE -> when {
        !state.approvalStatusMessage.isNullOrBlank() -> state.approvalStatusMessage
        state.agents.isEmpty() -> if (phoneConnected) "Add an agent on phone" else "Phone disconnected"
        state.captionText.isNotEmpty() -> state.captionText
        state.inputMode == CodecInputMode.WALKIE_TALKIE -> "Hold to talk"
        else -> "Tap CALL to start"
    }
}

@Composable
private fun CodecApprovalCard(
    approval: CodecApprovalItem,
    pendingCount: Int,
    statusMessage: String?,
    isRound: Boolean,
    onAllowOnce: () -> Unit,
    onDeny: () -> Unit,
    onBack: () -> Unit,
) {
    val scrollState = rememberScrollState()
    val hPad = if (isRound) 22.dp else 12.dp
    val vPad = if (isRound) 18.dp else 12.dp
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(scrollState)
            .padding(horizontal = hPad, vertical = vPad),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                text = "×",
                color = CodecTextDim,
                fontSize = 13.sp,
                modifier = Modifier
                    .clip(CircleShape)
                    .clickable(onClick = onBack)
                    .padding(horizontal = 6.dp, vertical = 2.dp),
            )
            Spacer(modifier = Modifier.width(4.dp))
            Text(
                text = if (pendingCount > 1) "APPROVAL 1/$pendingCount" else "APPROVAL",
                color = CodecAmber,
                fontSize = 9.5.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
                letterSpacing = 0.8.sp,
            )
        }

        Text(
            text = approval.agentName,
            color = CodecEmerald,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(CodecSurface)
                .border(1.dp, CodecAmber.copy(alpha = 0.7f), RoundedCornerShape(12.dp))
                .padding(horizontal = 10.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Text(
                text = approval.title,
                color = CodecText,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = approval.summary,
                color = CodecTextDim,
                fontSize = 10.sp,
                lineHeight = 12.sp,
            )
            if (approval.argumentsSummary.isNotEmpty()) {
                Text(
                    text = approval.argumentsSummary,
                    color = CodecCyan,
                    fontSize = 9.sp,
                    lineHeight = 11.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }

        if (!statusMessage.isNullOrBlank()) {
            Text(
                text = statusMessage,
                color = CodecCoral,
                fontSize = 9.sp,
                textAlign = TextAlign.Center,
            )
        }

        // Wrist approvals intentionally offer only Allow once or Deny (never "Always").
        Row(
            modifier = Modifier.fillMaxWidth(if (isRound) 0.86f else 1f),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(CodecCoral.copy(alpha = if (approval.submitting) 0.08f else 0.18f))
                    .border(1.2.dp, CodecCoral.copy(alpha = if (approval.submitting) 0.4f else 0.9f), RoundedCornerShape(17.dp))
                    .clickable(enabled = !approval.submitting, onClick = onDeny),
            ) {
                Text(
                    text = "DENY",
                    color = CodecCoral,
                    fontSize = 9.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }

            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1.3f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(CodecEmerald.copy(alpha = if (approval.submitting) 0.08f else 0.22f))
                    .border(1.2.dp, CodecEmerald.copy(alpha = if (approval.submitting) 0.4f else 0.95f), RoundedCornerShape(17.dp))
                    .clickable(enabled = !approval.submitting, onClick = onAllowOnce),
            ) {
                Text(
                    text = if (approval.submitting) "..." else "ALLOW",
                    color = CodecEmerald,
                    fontSize = 9.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
    }
}

@Composable
private fun CodecIncomingRingCard(
    ring: CodecRingAlert,
    bitmap: Bitmap?,
    pulsePhase: Float,
    isRound: Boolean,
    onReply: () -> Unit,
    onDismiss: () -> Unit,
) {
    val ringAccent = if (ring.priority == "urgent" || ring.reason == "approval_pending") CodecAmber else CodecEmerald
    val topPad = if (isRound) 16.dp else 10.dp
    val bottomPad = if (isRound) 18.dp else 10.dp
    val sidePad = if (isRound) 20.dp else 12.dp

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(top = topPad, bottom = bottomPad, start = sidePad, end = sidePad),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = if (ring.isCallbackReady) "CALLBACK" else "INCOMING",
            color = ringAccent,
            fontSize = 9.5.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.sp,
        )

        CodecCircularPortrait(
            bitmap = bitmap,
            initials = ring.agentName.take(2).uppercase(),
            turnState = CodecTurnState.LISTENING,
            amplitude = 0.45f,
            pulsePhase = pulsePhase,
            accentColor = ringAccent,
            diameter = 62.dp,
        )

        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                text = ring.agentName,
                color = CodecText,
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = ring.message,
                color = CodecTextDim,
                fontSize = 9.5.sp,
                lineHeight = 11.5.sp,
                textAlign = TextAlign.Center,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth(if (isRound) 0.76f else 0.9f),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(CodecSurface)
                    .border(1.dp, CodecHairline, RoundedCornerShape(17.dp))
                    .clickable(onClick = onDismiss),
            ) {
                Text(
                    text = if (ring.isCallbackReady) "LATER" else "OK",
                    color = CodecTextDim,
                    fontSize = 9.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1.25f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(ringAccent.copy(alpha = 0.22f))
                    .border(1.5.dp, ringAccent, RoundedCornerShape(17.dp))
                    .clickable(onClick = onReply),
            ) {
                Text(
                    text = if (ring.isCallbackReady) "ANSWER" else "REPLY",
                    color = ringAccent,
                    fontSize = 9.5.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
    }
}
