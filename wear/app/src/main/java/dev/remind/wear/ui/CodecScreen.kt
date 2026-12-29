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
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.rotary.onRotaryScrollEvent
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text
import dev.remind.wear.sync.CodecApprovalItem
import dev.remind.wear.sync.CodecInputMode
import dev.remind.wear.sync.CodecRingAlert
import dev.remind.wear.sync.CodecTurnState
import dev.remind.wear.sync.CodecUiState
import dev.remind.wear.sync.WearPortraitCache
import dev.remind.wear.sync.WristApprovalDecision
import kotlinx.coroutines.delay
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.sin

private val CodecBg = Color(0xFF040D09)
private val CodecPanel = Color(0xFF081A13)
private val CodecPhosphor = Color(0xFF28F5A0)
private val CodecPhosphorSoft = Color(0xFF158A5A)
private val CodecPhosphorDim = Color(0xFF0C3B28)
private val CodecCyan = Color(0xFF38E8FF)
private val CodecAmber = Color(0xFFFFB74D)
private val CodecRed = Color(0xFFFF5A5F)
private val CodecText = Color(0xFFD8FFE9)
private val CodecTextDim = Color(0xFF7CB89B)

@Composable
fun CodecScreen(
    state: CodecUiState,
    phoneConnected: Boolean,
    onStepAgent: (Int) -> Unit,
    onToggleInputMode: () -> Unit = {},
    onStartPushToTalk: () -> Unit,
    onFinishPushToTalk: () -> Unit,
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
    val focusRequester = remember { FocusRequester() }
    var rotaryAccum by remember { mutableFloatStateOf(0f) }
    var dragAccum by remember { mutableFloatStateOf(0f) }
    var staticBurstAlpha by remember { mutableFloatStateOf(0f) }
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

    LaunchedEffect(state.staticBurstNonce) {
        if (state.staticBurstNonce > 0) {
            for (step in 7 downTo 0) {
                staticBurstAlpha = (step / 7f) * 0.55f
                delay(36L)
            }
            staticBurstAlpha = 0f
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
            animation = tween(durationMillis = 1_400, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "pulse_phase",
    )

    val accentColor = when (state.turnState) {
        CodecTurnState.IDLE -> CodecPhosphor
        CodecTurnState.CONNECTING -> CodecCyan
        CodecTurnState.LISTENING -> CodecCyan
        CodecTurnState.THINKING -> CodecAmber
        CodecTurnState.SPEAKING -> CodecPhosphor
        CodecTurnState.ERROR -> CodecRed
    }

    val activeApproval = state.activeApproval
    val activeRing = state.activeRing

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(Color(0xFF0B241A), CodecBg, Color.Black),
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
                    onHorizontalDrag = { _, dragAmount ->
                        dragAccum += dragAmount
                    },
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

        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 14.dp, vertical = 10.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.SpaceBetween,
        ) {
            CodecHeaderHud(
                frequency = state.activeFrequency,
                agentIndex = state.selectedIndex,
                agentCount = state.agents.size,
                inputMode = state.inputMode,
                isTurnActive = state.isTurnActive,
                phoneConnected = phoneConnected,
                turnState = state.turnState,
                pulsePhase = pulsePhase,
                accentColor = accentColor,
                onToggleInputMode = onToggleInputMode,
                onBack = onBack,
            )

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.Center,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (state.agents.size > 1 && !state.isTurnActive) {
                    Text(
                        text = "<",
                        color = CodecPhosphorSoft,
                        fontSize = 15.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier
                            .clip(CircleShape)
                            .clickable { onStepAgent(-1) }
                            .padding(horizontal = 6.dp, vertical = 14.dp),
                    )
                }

                CodecPortraitViewport(
                    bitmap = portraitBitmap,
                    turnState = state.turnState,
                    amplitude = state.amplitude,
                    amplitudeHistory = state.amplitudeHistory,
                    pulsePhase = pulsePhase,
                    staticBurstAlpha = staticBurstAlpha,
                    staticBurstSeed = state.staticBurstNonce,
                    accentColor = accentColor,
                    passivePaused = state.passivePausedForCodec,
                    modifier = Modifier.size(width = 112.dp, height = 92.dp),
                )

                if (state.agents.size > 1 && !state.isTurnActive) {
                    Text(
                        text = ">",
                        color = CodecPhosphorSoft,
                        fontSize = 15.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier
                            .clip(CircleShape)
                            .clickable { onStepAgent(1) }
                            .padding(horizontal = 6.dp, vertical = 14.dp),
                    )
                }
            }

            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 6.dp),
            ) {
                Text(
                    text = activeAgent?.label?.uppercase() ?: "NO AGENT",
                    color = CodecText,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.8.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(modifier = Modifier.height(2.dp))
                val captionLine = buildCodecCaptionLine(state, elapsedSec, phoneConnected)
                Text(
                    text = captionLine,
                    color = when (state.turnState) {
                        CodecTurnState.ERROR -> CodecRed
                        CodecTurnState.SPEAKING -> CodecText
                        CodecTurnState.THINKING -> CodecAmber
                        CodecTurnState.LISTENING, CodecTurnState.CONNECTING -> CodecCyan
                        CodecTurnState.IDLE -> if (state.captionText.isNotEmpty()) CodecText else CodecTextDim
                    },
                    fontSize = 10.sp,
                    lineHeight = 12.sp,
                    fontFamily = FontFamily.Monospace,
                    textAlign = TextAlign.Center,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }

            CodecPttControl(
                turnState = state.turnState,
                inputMode = state.inputMode,
                speechDetected = state.speechDetected,
                hasAgent = activeAgent != null,
                accentColor = accentColor,
                onStartPushToTalk = onStartPushToTalk,
                onFinishPushToTalk = onFinishPushToTalk,
                onCancelTurn = onCancelTurn,
                onDetachTurn = onDetachTurn,
                onRefreshAgents = onRefreshAgents,
            )
        }
    }
}

@Composable
private fun CodecHeaderHud(
    frequency: String,
    agentIndex: Int,
    agentCount: Int,
    inputMode: CodecInputMode,
    isTurnActive: Boolean,
    phoneConnected: Boolean,
    turnState: CodecTurnState,
    pulsePhase: Float,
    accentColor: Color,
    onToggleInputMode: () -> Unit,
    onBack: () -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 4.dp),
    ) {
        Text(
            text = "x",
            color = CodecTextDim,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            modifier = Modifier
                .clip(CircleShape)
                .clickable(onClick = onBack)
                .padding(horizontal = 6.dp, vertical = 2.dp),
        )
        Spacer(modifier = Modifier.width(4.dp))
        Text(
            text = frequency,
            color = accentColor,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            letterSpacing = 0.8.sp,
        )
        Spacer(modifier = Modifier.width(5.dp))
        CodecSignalBars(
            connected = phoneConnected,
            turnState = turnState,
            pulsePhase = pulsePhase,
            accentColor = accentColor,
            modifier = Modifier.size(width = 20.dp, height = 10.dp),
        )
        Spacer(modifier = Modifier.width(5.dp))
        Text(
            text = inputMode.badgeLabel,
            color = if (inputMode == CodecInputMode.HANDS_FREE_VAD) CodecCyan else CodecPhosphor,
            fontSize = 8.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            modifier = Modifier
                .clip(RoundedCornerShape(6.dp))
                .background(CodecPanel)
                .border(
                    width = 1.dp,
                    color = if (inputMode == CodecInputMode.HANDS_FREE_VAD) {
                        CodecCyan.copy(alpha = 0.6f)
                    } else {
                        CodecPhosphorSoft
                    },
                    shape = RoundedCornerShape(6.dp),
                )
                .clickable(enabled = !isTurnActive, onClick = onToggleInputMode)
                .padding(horizontal = 5.dp, vertical = 1.dp),
        )
        if (agentCount > 1 && agentIndex >= 0) {
            Spacer(modifier = Modifier.width(4.dp))
            Text(
                text = "${agentIndex + 1}/$agentCount",
                color = CodecTextDim,
                fontSize = 8.sp,
                fontFamily = FontFamily.Monospace,
            )
        }
    }
}

@Composable
private fun CodecSignalBars(
    connected: Boolean,
    turnState: CodecTurnState,
    pulsePhase: Float,
    accentColor: Color,
    modifier: Modifier = Modifier,
) {
    Canvas(modifier = modifier) {
        val barCount = 5
        val gap = size.width * 0.08f
        val barW = (size.width - gap * (barCount - 1)) / barCount
        val activeBars = when {
            !connected -> 1
            turnState == CodecTurnState.CONNECTING || turnState == CodecTurnState.THINKING ->
                ((pulsePhase * barCount).toInt() % barCount) + 1
            turnState == CodecTurnState.ERROR -> 1
            else -> 5
        }
        for (i in 0 until barCount) {
            val hFrac = 0.30f + (i / (barCount - 1f)) * 0.70f
            val h = size.height * hFrac
            val x = i * (barW + gap)
            val y = size.height - h
            val color = when {
                !connected -> if (i == 0) CodecRed.copy(alpha = 0.7f) else CodecPhosphorDim
                i < activeBars -> accentColor
                else -> CodecPhosphorDim
            }
            drawRoundRect(
                color = color,
                topLeft = Offset(x, y),
                size = Size(barW, h),
                cornerRadius = CornerRadius(1.5f, 1.5f),
            )
        }
    }
}

@Composable
private fun CodecPortraitViewport(
    bitmap: Bitmap?,
    turnState: CodecTurnState,
    amplitude: Float,
    amplitudeHistory: List<Float>,
    pulsePhase: Float,
    staticBurstAlpha: Float,
    staticBurstSeed: Int,
    accentColor: Color,
    passivePaused: Boolean,
    modifier: Modifier = Modifier,
) {
    val phosphorFilter = remember {
        ColorFilter.colorMatrix(
            ColorMatrix(
                floatArrayOf(
                    0.55f, 0.15f, 0.05f, 0f, 0f,
                    0.18f, 0.92f, 0.18f, 0f, 10f,
                    0.08f, 0.24f, 0.62f, 0f, 4f,
                    0f, 0f, 0f, 1f, 0f,
                ),
            ),
        )
    }

    Box(
        modifier = modifier
            .clip(RoundedCornerShape(10.dp))
            .background(CodecPanel)
            .border(1.5.dp, accentColor.copy(alpha = 0.85f), RoundedCornerShape(10.dp)),
    ) {
        Canvas(modifier = Modifier.fillMaxSize()) {
            val w = size.width
            val h = size.height

            if (bitmap != null && !bitmap.isRecycled) {
                val img = bitmap.asImageBitmap()
                val side = minOf(img.width, img.height)
                val srcX = (img.width - side) / 2
                val srcY = (img.height - side) / 2
                val dstW = w.roundToInt().coerceAtLeast(1)
                val dstH = h.roundToInt().coerceAtLeast(1)
                drawImage(
                    image = img,
                    srcOffset = IntOffset(srcX, srcY),
                    srcSize = IntSize(side, side),
                    dstOffset = IntOffset.Zero,
                    dstSize = IntSize(dstW, dstH),
                    alpha = 0.92f,
                    colorFilter = phosphorFilter,
                )
            } else {
                drawRetroSilhouetteAndWave(
                    width = w,
                    height = h,
                    turnState = turnState,
                    amplitude = amplitude,
                    pulsePhase = pulsePhase,
                    accentColor = accentColor,
                )
            }

            // Subtle phosphor edge tint
            drawRect(
                brush = Brush.verticalGradient(
                    colors = listOf(
                        Color.Black.copy(alpha = 0.25f),
                        Color.Transparent,
                        Color.Black.copy(alpha = 0.68f),
                    ),
                ),
            )

            // Subtle horizontal CRT scanlines
            val scanStep = 3.dp.toPx().coerceAtLeast(2f)
            val scanAlpha = when (turnState) {
                CodecTurnState.CONNECTING, CodecTurnState.THINKING -> 0.20f
                else -> 0.13f
            }
            var y = 0f
            while (y < h) {
                drawLine(
                    color = Color.Black.copy(alpha = scanAlpha),
                    start = Offset(0f, y),
                    end = Offset(w, y),
                    strokeWidth = 1f,
                )
                y += scanStep
            }

            // Brief CRT static burst on connect or agent switch
            if (staticBurstAlpha > 0.01f) {
                val bands = 14
                for (i in 0 until bands) {
                    val hash = ((i * 73 + staticBurstSeed * 31 + (staticBurstAlpha * 100).toInt()) and 0xFF)
                    val bandY = (hash / 255f) * h
                    val bandH = (2f + (hash % 5))
                    val xStart = ((hash * 13) % 100) / 100f * (w * 0.35f)
                    drawRect(
                        color = CodecPhosphor.copy(alpha = staticBurstAlpha * (0.4f + (hash % 60) / 100f)),
                        topLeft = Offset(xStart, bandY),
                        size = Size(w - xStart, bandH),
                    )
                }
            }

            // Bottom live audio amplitude bars
            val barAreaHeight = h * 0.25f
            val barBaseY = h - 4.dp.toPx()
            val barCount = amplitudeHistory.size.coerceAtLeast(1)
            val padX = 6.dp.toPx()
            val usableW = (w - padX * 2f).coerceAtLeast(1f)
            val stepX = usableW / barCount
            val barW = (stepX * 0.64f).coerceAtLeast(2f)

            for (i in 0 until barCount) {
                val rawLevel = when (turnState) {
                    CodecTurnState.LISTENING, CodecTurnState.SPEAKING -> amplitudeHistory[i]
                    CodecTurnState.CONNECTING, CodecTurnState.THINKING -> {
                        val wave = sin(((i.toFloat() / barCount) + pulsePhase) * 2f * PI.toFloat())
                        0.15f + 0.32f * ((wave + 1f) * 0.5f)
                    }
                    CodecTurnState.ERROR -> if (i % 3 == 0) 0.25f else 0.06f
                    CodecTurnState.IDLE -> 0.08f
                }.coerceIn(0.06f, 1f)

                val bh = barAreaHeight * rawLevel
                val bx = padX + i * stepX
                drawRoundRect(
                    color = accentColor.copy(alpha = 0.88f),
                    topLeft = Offset(bx, barBaseY - bh),
                    size = Size(barW, bh),
                    cornerRadius = CornerRadius(1.5f, 1.5f),
                )
            }

            // Corner reticles
            val reticle = 8.dp.toPx()
            val stroke = 1.5.dp.toPx()
            drawLine(accentColor, Offset(3f, 3f), Offset(3f + reticle, 3f), stroke)
            drawLine(accentColor, Offset(3f, 3f), Offset(3f, 3f + reticle), stroke)
            drawLine(accentColor, Offset(w - 3f, 3f), Offset(w - 3f - reticle, 3f), stroke)
            drawLine(accentColor, Offset(w - 3f, 3f), Offset(w - 3f, 3f + reticle), stroke)
        }

        val badge = when (turnState) {
            CodecTurnState.IDLE -> "STBY"
            CodecTurnState.CONNECTING -> "LINK"
            CodecTurnState.LISTENING -> "TX"
            CodecTurnState.THINKING -> "PROC"
            CodecTurnState.SPEAKING -> "RX"
            CodecTurnState.ERROR -> "ERR"
        }
        Text(
            text = badge,
            color = accentColor,
            fontSize = 8.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            modifier = Modifier
                .align(Alignment.TopEnd)
                .padding(top = 4.dp, end = 6.dp)
                .background(Color.Black.copy(alpha = 0.65f), RoundedCornerShape(3.dp))
                .padding(horizontal = 4.dp, vertical = 1.dp),
        )

        if (passivePaused) {
            Text(
                text = "MUTE AMB",
                color = CodecAmber,
                fontSize = 7.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(top = 4.dp, start = 6.dp)
                    .background(Color.Black.copy(alpha = 0.65f), RoundedCornerShape(3.dp))
                    .padding(horizontal = 3.dp, vertical = 1.dp),
            )
        }
    }
}

private fun androidx.compose.ui.graphics.drawscope.DrawScope.drawRetroSilhouetteAndWave(
    width: Float,
    height: Float,
    turnState: CodecTurnState,
    amplitude: Float,
    pulsePhase: Float,
    accentColor: Color,
) {
    // Subtle phosphor tactical grid
    val gridColor = CodecPhosphorDim.copy(alpha = 0.55f)
    val cols = 6
    val rows = 4
    for (c in 1 until cols) {
        val x = (width / cols) * c
        drawLine(gridColor, Offset(x, 0f), Offset(x, height), strokeWidth = 1f)
    }
    for (r in 1 until rows) {
        val y = (height / rows) * r
        drawLine(gridColor, Offset(0f, y), Offset(width, y), strokeWidth = 1f)
    }

    // Retro operator head + shoulders silhouette
    val cx = width * 0.5f
    val headRadius = minOf(width, height) * 0.18f
    val headCy = height * 0.34f
    val silColor = accentColor.copy(alpha = 0.28f)
    val outlineColor = accentColor.copy(alpha = 0.72f)

    drawCircle(color = silColor, radius = headRadius, center = Offset(cx, headCy))
    drawCircle(
        color = outlineColor,
        radius = headRadius,
        center = Offset(cx, headCy),
        style = Stroke(width = 1.5.dp.toPx()),
    )

    val shoulders = Path().apply {
        val topY = headCy + headRadius * 1.15f
        val bottomY = height * 0.80f
        moveTo(cx - width * 0.26f, bottomY)
        quadraticTo(cx - width * 0.24f, topY, cx, topY)
        quadraticTo(cx + width * 0.24f, topY, cx + width * 0.26f, bottomY)
        close()
    }
    drawPath(path = shoulders, color = silColor)
    drawPath(path = shoulders, color = outlineColor, style = Stroke(width = 1.5.dp.toPx()))

    // Center reactive Codec oscilloscope line
    val waveY = height * 0.54f
    val waveAmp = when (turnState) {
        CodecTurnState.LISTENING, CodecTurnState.SPEAKING -> (height * 0.16f) * (0.25f + amplitude * 0.9f)
        CodecTurnState.CONNECTING, CodecTurnState.THINKING -> height * 0.08f
        else -> height * 0.03f
    }
    val wavePath = Path()
    val steps = 28
    for (i in 0..steps) {
        val frac = i.toFloat() / steps
        val x = frac * width
        val env = sin(frac * PI.toFloat())
        val osc = sin((frac * 6f + pulsePhase * 2f) * PI.toFloat())
        val y = waveY + osc * waveAmp * env
        if (i == 0) wavePath.moveTo(x, y) else wavePath.lineTo(x, y)
    }
    drawPath(
        path = wavePath,
        color = accentColor.copy(alpha = 0.85f),
        style = Stroke(width = 1.5.dp.toPx(), cap = StrokeCap.Round),
    )
}

@Composable
private fun CodecPttControl(
    turnState: CodecTurnState,
    inputMode: CodecInputMode,
    speechDetected: Boolean,
    hasAgent: Boolean,
    accentColor: Color,
    onStartPushToTalk: () -> Unit,
    onFinishPushToTalk: () -> Unit,
    onCancelTurn: () -> Unit,
    onDetachTurn: () -> Unit,
    onRefreshAgents: () -> Unit,
) {
    if (hasAgent && turnState == CodecTurnState.THINKING) {
        Row(
            modifier = Modifier.fillMaxWidth(0.84f),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1.25f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(CodecCyan.copy(alpha = 0.16f))
                    .border(1.5.dp, CodecCyan, RoundedCornerShape(18.dp))
                    .clickable(onClick = onDetachTurn),
            ) {
                Text(
                    text = "BG · RING ME",
                    color = CodecCyan,
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.6.sp,
                )
            }
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(0.75f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(CodecPanel)
                    .border(1.dp, CodecTextDim, RoundedCornerShape(18.dp))
                    .clickable(onClick = onCancelTurn),
            ) {
                Text(
                    text = "STOP",
                    color = CodecTextDim,
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
        return
    }

    val label = when {
        !hasAgent -> "SYNC AGENTS"
        turnState == CodecTurnState.LISTENING -> when (inputMode) {
            CodecInputMode.HANDS_FREE_VAD -> if (speechDetected) "SEND NOW" else "CANCEL"
            CodecInputMode.WALKIE_TALKIE -> "RELEASE TO SEND"
        }
        turnState == CodecTurnState.CONNECTING -> "CANCEL"
        turnState == CodecTurnState.THINKING -> "CANCEL"
        turnState == CodecTurnState.SPEAKING -> "STOP"
        inputMode == CodecInputMode.WALKIE_TALKIE -> "HOLD TO TALK"
        else -> "TALK"
    }

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
            .fillMaxWidth(0.76f)
            .height(34.dp)
            .clip(RoundedCornerShape(18.dp))
            .background(
                if (turnState == CodecTurnState.LISTENING) {
                    CodecCyan.copy(alpha = 0.25f)
                } else {
                    CodecPanel
                },
            )
            .border(1.5.dp, accentColor, RoundedCornerShape(18.dp))
            .pointerInput(turnState, inputMode, speechDetected, hasAgent) {
                detectTapGestures(
                    onPress = {
                        if (!hasAgent) {
                            tryAwaitRelease()
                            onRefreshAgents()
                            return@detectTapGestures
                        }
                        when (turnState) {
                            CodecTurnState.IDLE, CodecTurnState.ERROR -> {
                                if (inputMode == CodecInputMode.WALKIE_TALKIE) {
                                    // Strict hold-to-talk: release always ends capture (never latches open).
                                    onStartPushToTalk()
                                    tryAwaitRelease()
                                    onFinishPushToTalk()
                                } else {
                                    // Hands-free VAD: single tap starts listening; auto-sends on silence.
                                    tryAwaitRelease()
                                    onStartPushToTalk()
                                }
                            }
                            CodecTurnState.LISTENING -> {
                                tryAwaitRelease()
                                if (inputMode == CodecInputMode.HANDS_FREE_VAD && !speechDetected) {
                                    onCancelTurn()
                                } else {
                                    onFinishPushToTalk()
                                }
                            }
                            CodecTurnState.CONNECTING,
                            CodecTurnState.THINKING,
                            CodecTurnState.SPEAKING,
                            -> {
                                tryAwaitRelease()
                                onCancelTurn()
                            }
                        }
                    },
                )
            },
    ) {
        Text(
            text = label,
            color = accentColor,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.2.sp,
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
            "Listening · speak now"
        }
        CodecInputMode.WALKIE_TALKIE -> "TX 0:%02d · Release to send".format(elapsedSec)
    }
    CodecTurnState.CONNECTING -> state.statusText.ifEmpty { "Opening Codec link..." }
    CodecTurnState.THINKING -> state.statusText.ifEmpty {
        state.transcript.ifEmpty { "Waiting for reply..." }
    }
    CodecTurnState.SPEAKING -> state.captionText.ifEmpty { "Receiving voice..." }
    CodecTurnState.ERROR -> state.errorMessage ?: "Codec link error"
    CodecTurnState.IDLE -> when {
        !state.approvalStatusMessage.isNullOrBlank() -> state.approvalStatusMessage
        state.agents.isEmpty() -> if (phoneConnected) "Add an agent on phone" else "Phone disconnected"
        state.captionText.isNotEmpty() -> state.captionText
        state.inputMode == CodecInputMode.WALKIE_TALKIE -> "Hold to talk"
        else -> "Tap TALK · auto-sends"
    }
}

@Composable
private fun CodecApprovalCard(
    approval: CodecApprovalItem,
    pendingCount: Int,
    statusMessage: String?,
    onAllowOnce: () -> Unit,
    onDeny: () -> Unit,
    onBack: () -> Unit,
) {
    val scrollState = rememberScrollState()
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(scrollState)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                text = "x",
                color = CodecTextDim,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier
                    .clip(CircleShape)
                    .clickable(onClick = onBack)
                    .padding(horizontal = 6.dp, vertical = 2.dp),
            )
            Spacer(modifier = Modifier.width(4.dp))
            Text(
                text = if (pendingCount > 1) "APPROVAL 1/$pendingCount" else "APPROVAL",
                color = CodecAmber,
                fontSize = 10.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
                letterSpacing = 1.sp,
            )
        }

        Text(
            text = approval.agentName.uppercase(),
            color = CodecPhosphor,
            fontSize = 10.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(CodecPanel)
                .border(1.dp, CodecAmber.copy(alpha = 0.75f), RoundedCornerShape(10.dp))
                .padding(horizontal = 10.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Text(
                text = approval.title,
                color = CodecText,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
            )
            val metaLine = buildString {
                if (approval.actionType.isNotEmpty()) append(approval.actionType)
                if (approval.scope.isNotEmpty()) {
                    if (isNotEmpty()) append(" · ")
                    append(approval.scope)
                }
            }
            if (metaLine.isNotEmpty()) {
                Text(
                    text = metaLine,
                    color = CodecAmber,
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
            Text(
                text = approval.summary,
                color = CodecTextDim,
                fontSize = 10.sp,
                lineHeight = 12.sp,
                fontFamily = FontFamily.Monospace,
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
                color = CodecRed,
                fontSize = 9.sp,
                fontFamily = FontFamily.Monospace,
                textAlign = TextAlign.Center,
            )
        }

        // Wrist approvals intentionally offer only Allow once or Deny (never "Always").
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(CodecRed.copy(alpha = if (approval.submitting) 0.08f else 0.18f))
                    .border(1.5.dp, CodecRed.copy(alpha = if (approval.submitting) 0.4f else 0.9f), RoundedCornerShape(17.dp))
                    .clickable(enabled = !approval.submitting, onClick = onDeny),
            ) {
                Text(
                    text = "DENY",
                    color = CodecRed,
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }

            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1.35f)
                    .height(34.dp)
                    .clip(RoundedCornerShape(17.dp))
                    .background(CodecPhosphor.copy(alpha = if (approval.submitting) 0.08f else 0.22f))
                    .border(1.5.dp, CodecPhosphor.copy(alpha = if (approval.submitting) 0.4f else 0.95f), RoundedCornerShape(17.dp))
                    .clickable(enabled = !approval.submitting, onClick = onAllowOnce),
            ) {
                Text(
                    text = if (approval.submitting) "SENDING..." else "ALLOW ONCE",
                    color = CodecPhosphor,
                    fontSize = 10.sp,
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
    onReply: () -> Unit,
    onDismiss: () -> Unit,
) {
    val ringAccent = if (ring.priority == "urgent" || ring.reason == "approval_pending") CodecAmber else CodecPhosphor
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 14.dp, vertical = 12.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.SpaceBetween,
    ) {
        Text(
            text = "${if (ring.isCallbackReady) "CALLBACK" else "CALL"} · ${ring.agentName.uppercase()}",
            color = ringAccent,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.sp,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )

        CodecPortraitViewport(
            bitmap = bitmap,
            turnState = CodecTurnState.CONNECTING,
            amplitude = 0.6f,
            amplitudeHistory = List(CodecUiState.AMPLITUDE_HISTORY_SIZE) { 0.45f },
            pulsePhase = pulsePhase,
            staticBurstAlpha = 0f,
            staticBurstSeed = 1,
            accentColor = ringAccent,
            passivePaused = false,
            modifier = Modifier.size(width = 86.dp, height = 68.dp),
        )

        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 6.dp),
        ) {
            Text(
                text = ring.title,
                color = CodecText,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
                textAlign = TextAlign.Center,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = ring.message,
                color = CodecTextDim,
                fontSize = 9.sp,
                lineHeight = 11.sp,
                fontFamily = FontFamily.Monospace,
                textAlign = TextAlign.Center,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth(0.9f),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1f)
                    .height(32.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(CodecPanel)
                    .border(1.dp, CodecTextDim, RoundedCornerShape(16.dp))
                    .clickable(onClick = onDismiss),
            ) {
                Text(
                    text = if (ring.isCallbackReady) "LATER" else "OK",
                    color = CodecTextDim,
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1.2f)
                    .height(32.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(ringAccent.copy(alpha = 0.22f))
                    .border(1.5.dp, ringAccent, RoundedCornerShape(16.dp))
                    .clickable(onClick = onReply),
            ) {
                Text(
                    text = if (ring.isCallbackReady) "ANSWER" else "REPLY",
                    color = ringAccent,
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.Bold,
                )
            }
        }
    }
}
