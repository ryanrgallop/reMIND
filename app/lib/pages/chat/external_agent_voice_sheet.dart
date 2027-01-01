import 'dart:async';
import 'dart:collection';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:audio_session/audio_session.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:just_audio/just_audio.dart';
import 'package:path_provider/path_provider.dart';
import 'package:permission_handler/permission_handler.dart';

import 'package:omi/backend/http/api/external_agents.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/services/services.dart';
import 'package:omi/ui/selfhost/external_agent_widgets.dart';
import 'package:omi/ui/ui.dart';
import 'package:omi/utils/audio/wav_bytes.dart';

enum PhoneVoiceInputMode {
  handsFreeVad('vad', 'AUTO'),
  walkieTalkie('ptt', 'HOLD');

  const PhoneVoiceInputMode(this.wireValue, this.label);

  final String wireValue;
  final String label;

  PhoneVoiceInputMode toggled() =>
      this == PhoneVoiceInputMode.handsFreeVad ? PhoneVoiceInputMode.walkieTalkie : PhoneVoiceInputMode.handsFreeVad;

  static PhoneVoiceInputMode fromWire(String? raw) {
    return (raw ?? '').trim().toLowerCase() == 'ptt'
        ? PhoneVoiceInputMode.walkieTalkie
        : PhoneVoiceInputMode.handsFreeVad;
  }
}

enum PhoneVoiceVadDecision {
  continueListening,
  autoSend,
  noSpeechTimeout,
}

/// Adaptive speech-endpoint detector matching the watch Codec hands-free behavior.
class PhoneVoiceVadDetector {
  PhoneVoiceVadDetector({
    this.minSpeechMs = 180,
    this.trailingSilenceMs = 850,
    this.noSpeechTimeoutMs = 8000,
    this.minTotalDurationMs = 600,
  });

  final int minSpeechMs;
  final int trailingSilenceMs;
  final int noSpeechTimeoutMs;
  final int minTotalDurationMs;

  double _noiseFloor = 0.03;
  int _speechAccumMs = 0;
  int _lastTimestampMs = 0;
  int _lastSpeechMs = 0;
  bool _speechDetected = false;

  bool get hasDetectedSpeech => _speechDetected;

  PhoneVoiceVadDecision onFrame(double level, int elapsedMs) {
    final dt = (elapsedMs - _lastTimestampMs).clamp(0, 250);
    _lastTimestampMs = elapsedMs;

    final clamped = level.clamp(0.0, 1.0);
    final onsetThreshold = math.max(0.11, _noiseFloor * 2.4 + 0.035);
    final holdThreshold = math.max(0.075, _noiseFloor * 1.7 + 0.02);
    final activeThreshold = _speechDetected ? holdThreshold : onsetThreshold;

    if (clamped >= activeThreshold) {
      _speechAccumMs += dt;
      _lastSpeechMs = elapsedMs;
      if (!_speechDetected && _speechAccumMs >= minSpeechMs) {
        _speechDetected = true;
      }
    } else {
      if (!_speechDetected) {
        _speechAccumMs = math.max(0, _speechAccumMs - dt ~/ 2);
        _noiseFloor = (_noiseFloor * 0.92 + clamped * 0.08).clamp(0.015, 0.14);
      }
    }

    if (_speechDetected) {
      if (elapsedMs >= minTotalDurationMs && (elapsedMs - _lastSpeechMs) >= trailingSilenceMs) {
        return PhoneVoiceVadDecision.autoSend;
      }
      return PhoneVoiceVadDecision.continueListening;
    }

    if (elapsedMs >= noSpeechTimeoutMs) {
      return PhoneVoiceVadDecision.noSpeechTimeout;
    }
    return PhoneVoiceVadDecision.continueListening;
  }
}

enum _VoiceSessionState {
  idle,
  listening,
  thinking,
  speaking,
  error,
}

class _QueuedAudioChunk {
  const _QueuedAudioChunk({
    this.bytes,
    this.audioUrl,
    required this.contentType,
  });

  final Uint8List? bytes;
  final String? audioUrl;
  final String contentType;
}

typedef VoiceTurnStreamRunner = Stream<ExternalAgentVoiceTurnEvent> Function({
  required String agentId,
  required Uint8List wavBytes,
  String? chatSessionId,
  http.Client? client,
});

typedef VoiceAudioFetcher = Future<Uint8List> Function(String audioUrl);
typedef VoiceAudioPlayerCallback = Future<void> Function(Uint8List bytes, String contentType);
typedef PendingRingsFetcher = Future<List<ExternalAgentRing>> Function();
typedef RingAckCallback = Future<void> Function(String ringId, {bool dismiss});

Future<void> showExternalAgentVoiceSheet(
  BuildContext context, {
  required ExternalAgent agent,
  MessageProvider? messageProvider,
  ExternalAgentRing? initialIncomingRing,
}) async {
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    backgroundColor: OmiColors.surface1,
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
    ),
    builder: (_) => ExternalAgentVoiceSheet(
      agent: agent,
      messageProvider: messageProvider,
      initialIncomingRing: initialIncomingRing,
      autoStartOnOpen: initialIncomingRing == null,
    ),
  );
}

/// Opaque full-screen call route used when answering over the lock screen so no
/// underlying app content (chats, memories, settings) is exposed while locked.
Future<void> showExternalAgentVoiceFullScreenCall(
  BuildContext context, {
  required ExternalAgent agent,
  MessageProvider? messageProvider,
  ExternalAgentRing? initialIncomingRing,
}) async {
  await Navigator.of(context, rootNavigator: true).push<void>(
    MaterialPageRoute<void>(
      fullscreenDialog: true,
      builder: (_) => Scaffold(
        backgroundColor: const Color(0xFF0B0F17),
        body: SafeArea(
          child: Center(
            child: SingleChildScrollView(
              child: ExternalAgentVoiceSheet(
                agent: agent,
                messageProvider: messageProvider,
                initialIncomingRing: initialIncomingRing,
                autoStartOnOpen: initialIncomingRing == null,
              ),
            ),
          ),
        ),
      ),
    ),
  );
}

class ExternalAgentVoiceSheet extends StatefulWidget {
  const ExternalAgentVoiceSheet({
    super.key,
    required this.agent,
    this.messageProvider,
    this.initialIncomingRing,
    this.micOverride,
    this.voiceTurnRunner,
    this.audioFetcher,
    this.audioPlayerCallback,
    this.pendingRingsFetcher,
    this.ringAckCallback,
    this.callbackPollInterval = const Duration(seconds: 4),
    this.autoStartOnOpen = true,
  });

  final ExternalAgent agent;
  final MessageProvider? messageProvider;
  final ExternalAgentRing? initialIncomingRing;
  final IMicRecorderService? micOverride;
  final VoiceTurnStreamRunner? voiceTurnRunner;
  final VoiceAudioFetcher? audioFetcher;
  final VoiceAudioPlayerCallback? audioPlayerCallback;
  final PendingRingsFetcher? pendingRingsFetcher;
  final RingAckCallback? ringAckCallback;
  final Duration callbackPollInterval;
  final bool autoStartOnOpen;

  @override
  State<ExternalAgentVoiceSheet> createState() => _ExternalAgentVoiceSheetState();
}

class _ExternalAgentVoiceSheetState extends State<ExternalAgentVoiceSheet> {
  static const _modePrefKey = 'external_agent_voice_input_mode';
  static const _wearChannel = MethodChannel('com.omi/wear_companion');

  PhoneVoiceInputMode _inputMode = PhoneVoiceInputMode.handsFreeVad;
  _VoiceSessionState _state = _VoiceSessionState.idle;
  bool _screenKeepAwake = false;
  double _amplitude = 0.0;
  bool _speechDetected = false;
  String _transcript = '';
  String _statusText = '';
  String _replyText = '';
  String? _errorText;
  String? _chatSessionId;
  bool _callActive = false;
  bool _lastTurnDelegated = false;
  bool _waitingForCallback = false;
  ExternalAgentRing? _readyCallback;

  final List<int> _pcmChunks = [];
  PhoneVoiceVadDetector? _vad;
  bool _finishingCapture = false;
  bool _currentListenWasAutoRearm = false;
  Timer? _rearmTimer;

  http.Client? _activeHttpClient;
  StreamSubscription<ExternalAgentVoiceTurnEvent>? _turnSub;
  AudioPlayer? _audioPlayer;
  final ListQueue<_QueuedAudioChunk> _audioQueue = ListQueue<_QueuedAudioChunk>();
  bool _drainingAudioQueue = false;
  bool _turnStreamFinished = true;
  int _audioQueueGeneration = 0;
  Timer? _callbackPollTimer;
  int _callbackPollTicks = 0;
  final Set<String> _seenRingIds = <String>{};

  IMicRecorderService get _mic => widget.micOverride ?? ServiceManager.instance().phoneMic;

  @override
  void initState() {
    super.initState();
    try {
      final saved = SharedPreferencesUtil().getString(_modePrefKey);
      _inputMode = PhoneVoiceInputMode.fromWire(saved);
    } catch (_) {
      _inputMode = PhoneVoiceInputMode.handsFreeVad;
    }
    final incoming = widget.initialIncomingRing;
    if (incoming != null) {
      // Answering an incoming call always starts in two-way hands-free voice mode
      // so the mic opens immediately after the agent's opening audio finishes.
      _inputMode = PhoneVoiceInputMode.handsFreeVad;
      _seenRingIds.add(incoming.id);
      _chatSessionId = incoming.chatSessionId;
      _replyText = incoming.replyText ?? incoming.message;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) {
          unawaited(_playReadyCallback(incoming));
        }
      });
      return;
    }

    _checkPendingCallbacksOnce();
    if (widget.voiceTurnRunner == null) {
      unawaited(ExternalAgentsApi.warmAgent(widget.agent.id));
    }
    if (widget.autoStartOnOpen && _inputMode == PhoneVoiceInputMode.handsFreeVad) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _state == _VoiceSessionState.idle && _readyCallback == null) {
          unawaited(_startListening());
        }
      });
    }
  }

  void _syncScreenKeepAwake() {
    final shouldKeepAwake = _state == _VoiceSessionState.listening ||
        _state == _VoiceSessionState.thinking ||
        _state == _VoiceSessionState.speaking;
    if (shouldKeepAwake == _screenKeepAwake) return;
    _screenKeepAwake = shouldKeepAwake;
    if (!Platform.isAndroid) return;
    unawaited(
      _wearChannel.invokeMethod<bool>('setVoiceKeepScreenOn', {'enabled': shouldKeepAwake}).catchError((Object _) => false),
    );
  }

  @override
  void setState(VoidCallback fn) {
    super.setState(fn);
    _syncScreenKeepAwake();
  }

  @override
  void dispose() {
    if (_screenKeepAwake && Platform.isAndroid) {
      _screenKeepAwake = false;
      unawaited(
        _wearChannel.invokeMethod<bool>('setVoiceKeepScreenOn', {'enabled': false}).catchError((Object _) => false),
      );
    }
    _rearmTimer?.cancel();
    _callbackPollTimer?.cancel();
    _turnSub?.cancel();
    _activeHttpClient?.close();
    if (_state == _VoiceSessionState.listening) {
      _mic.stop();
    }
    _audioPlayer?.dispose();
    super.dispose();
  }

  void _toggleInputMode() {
    if (_state != _VoiceSessionState.idle && _state != _VoiceSessionState.error) return;
    final next = _inputMode.toggled();
    OmiHaptics.selection();
    try {
      SharedPreferencesUtil().saveString(_modePrefKey, next.wireValue);
    } catch (_) {}
    setState(() {
      _inputMode = next;
      _errorText = null;
    });
  }

  Future<void> _startListening({bool fromAutoRearm = false}) async {
    if (_state == _VoiceSessionState.listening) return;
    _rearmTimer?.cancel();
    if (widget.micOverride == null) {
      final status = await Permission.microphone.request();
      if (!status.isGranted) {
        if (!mounted) return;
        setState(() {
          _callActive = false;
          _state = _VoiceSessionState.error;
          _errorText = 'Microphone permission is required for voice mode.';
        });
        return;
      }
    }

    await _stopAudioPlayback(endCall: false);
    _pcmChunks.clear();
    _finishingCapture = false;
    _currentListenWasAutoRearm = fromAutoRearm;
    _lastTurnDelegated = false;
    _callActive = _inputMode == PhoneVoiceInputMode.handsFreeVad;
    _vad = _inputMode == PhoneVoiceInputMode.handsFreeVad
        ? PhoneVoiceVadDetector(noSpeechTimeoutMs: fromAutoRearm ? 12000 : 8000)
        : null;
    OmiHaptics.selection();

    if (!mounted) return;
    setState(() {
      _state = _VoiceSessionState.listening;
      _speechDetected = false;
      _amplitude = 0.08;
      _transcript = '';
      _statusText = _inputMode == PhoneVoiceInputMode.handsFreeVad ? 'Listening · speak now' : 'Recording...';
      _errorText = null;
    });

    try {
      await _mic.start(
        onByteReceived: _onMicBytes,
        onRecording: () {},
        onStop: () {},
        onInitializing: () {},
        onStalled: () {
          if (!mounted || _state != _VoiceSessionState.listening || _finishingCapture) return;
          _mic.stop();
          setState(() {
            _callActive = false;
            _state = _VoiceSessionState.error;
            _errorText = 'Microphone stopped receiving audio. Tap Call to retry.';
          });
        },
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _state = _VoiceSessionState.error;
        _errorText = 'Could not start microphone.';
      });
    }
  }

  void _onMicBytes(Uint8List bytes) {
    if (_state != _VoiceSessionState.listening || _finishingCapture || bytes.isEmpty) return;
    _pcmChunks.addAll(bytes);

    double sumSq = 0;
    final sampleCount = bytes.length ~/ 2;
    for (int i = 0; i < bytes.length - 1; i += 2) {
      int sample = bytes[i] | (bytes[i + 1] << 8);
      if (sample > 32767) sample -= 65536;
      sumSq += sample * sample;
    }
    final rms = sampleCount > 0 ? math.sqrt(sumSq / sampleCount) / 32768.0 : 0.0;
    final level = math.pow(rms, 0.55).toDouble().clamp(0.0, 1.0);

    final vad = _vad;
    if (vad != null) {
      final elapsedMs = (_pcmChunks.length * 1000) ~/ 32000;
      final decision = vad.onFrame(level, elapsedMs);
      if (mounted) {
        setState(() {
          _amplitude = level;
          if (vad.hasDetectedSpeech && !_speechDetected) {
            _speechDetected = true;
            _statusText = 'Hearing you...';
          }
        });
      }
      if (decision == PhoneVoiceVadDecision.autoSend) {
        unawaited(_finishListeningAndSend());
      } else if (decision == PhoneVoiceVadDecision.noSpeechTimeout) {
        unawaited(
          _cancelListening(
            message: _currentListenWasAutoRearm ? 'Listening paused · tap Call to continue' : 'No speech detected',
          ),
        );
      }
    } else if (mounted) {
      setState(() {
        _amplitude = level;
      });
    }
  }

  Future<void> _cancelListening({String? message}) async {
    if (_finishingCapture) return;
    _finishingCapture = true;
    _rearmTimer?.cancel();
    _callActive = false;
    _mic.stop();
    _pcmChunks.clear();
    if (!mounted) return;
    setState(() {
      _state = _VoiceSessionState.idle;
      _amplitude = 0.0;
      _speechDetected = false;
      _statusText = message ?? '';
    });
  }

  Future<void> _finishListeningAndSend() async {
    if (_state != _VoiceSessionState.listening || _finishingCapture) return;
    _finishingCapture = true;
    _mic.stop();

    if (_pcmChunks.length < 3200) {
      _pcmChunks.clear();
      if (!mounted) return;
      setState(() {
        _state = _VoiceSessionState.idle;
        _amplitude = 0.0;
        _statusText = 'Tap Talk and speak clearly';
      });
      return;
    }

    final pcmBytes = Uint8List.fromList(_pcmChunks);
    _pcmChunks.clear();
    final wavBytes = WavBytes.fromPcm(pcmBytes, sampleRate: 16000, numChannels: 1).asBytes();
    await _sendVoiceTurn(wavBytes);
  }

  Future<void> _sendVoiceTurn(Uint8List wavBytes) async {
    _turnSub?.cancel();
    _activeHttpClient?.close();
    _clearAudioQueue();
    _turnStreamFinished = false;
    final turnGen = _audioQueueGeneration;
    final httpClient = http.Client();
    _activeHttpClient = httpClient;

    if (!mounted) return;
    setState(() {
      _state = _VoiceSessionState.thinking;
      _amplitude = 0.0;
      _statusText = 'Sending to ${widget.agent.displayName}...';
      _errorText = null;
    });

    final runner = widget.voiceTurnRunner ?? ExternalAgentsApi.sendVoiceTurnStream;
    String? pendingAudioUrl;
    Uint8List? pendingAudioBytes;
    String pendingAudioCt = 'audio/mpeg';
    int streamedChunksThisTurn = 0;
    final deltaBuffer = StringBuffer();

    final stream = runner(
      agentId: widget.agent.id,
      wavBytes: wavBytes,
      chatSessionId: _chatSessionId,
      client: httpClient,
    );

    _turnSub = stream.listen(
      (event) {
        if (!mounted || turnGen != _audioQueueGeneration) return;
        switch (event.type) {
          case 'transcript':
            setState(() {
              _transcript = event.transcript ?? '';
              _chatSessionId = event.chatSessionId ?? _chatSessionId;
              _statusText = 'Thinking...';
            });
            break;
          case 'status':
          case 'tool':
            setState(() {
              _statusText = event.statusText ?? 'Working...';
            });
            break;
          case 'delta':
            if (event.deltaText != null && event.deltaText!.isNotEmpty) {
              deltaBuffer.write(event.deltaText);
              setState(() {
                _replyText = deltaBuffer.toString();
              });
            }
            break;
          case 'audio_chunk':
            final hasChunkBytes = event.audioBytes != null && event.audioBytes!.isNotEmpty;
            final hasChunkUrl = event.audioUrl != null && event.audioUrl!.isNotEmpty;
            if (hasChunkBytes || hasChunkUrl) {
              streamedChunksThisTurn++;
              if (deltaBuffer.isEmpty && event.chunkText != null && event.chunkText!.isNotEmpty) {
                setState(() {
                  _replyText = event.chunkText!;
                });
              }
              _enqueueAudioChunk(
                _QueuedAudioChunk(
                  bytes: event.audioBytes,
                  audioUrl: event.audioUrl,
                  contentType: event.audioContentType ?? 'audio/mpeg',
                ),
                turnGen,
              );
            }
            break;
          case 'audio':
            pendingAudioUrl = event.audioUrl;
            pendingAudioBytes = event.audioBytes ?? pendingAudioBytes;
            pendingAudioCt = event.audioContentType ?? 'audio/mpeg';
            break;
          case 'delegated':
            _lastTurnDelegated = true;
            _callActive = false;
            setState(() {
              _waitingForCallback = true;
              _replyText = event.replyText ?? _replyText;
              _statusText = 'Working in background · will notify you';
            });
            _startCallbackPolling();
            break;
          case 'done':
            _turnStreamFinished = true;
            final reply = (event.replyText ?? deltaBuffer.toString()).trim();
            final audioUrl = event.audioUrl ?? pendingAudioUrl;
            final audioBytes = event.audioBytes ?? pendingAudioBytes;
            final audioCt = event.audioContentType ?? pendingAudioCt;
            if (event.delegated) {
              _lastTurnDelegated = true;
              _callActive = false;
              _waitingForCallback = true;
              _startCallbackPolling();
            }
            setState(() {
              _replyText = reply;
              _chatSessionId = event.chatSessionId ?? _chatSessionId;
              _statusText = event.delegated
                  ? 'Working in background · will notify you'
                  : (_drainingAudioQueue ? 'Speaking...' : '');
            });
            widget.messageProvider?.refreshMessages();
            if (streamedChunksThisTurn > 0) {
              if (!_drainingAudioQueue && _audioQueue.isEmpty) {
                setState(() {
                  _state = _VoiceSessionState.idle;
                  if (_statusText == 'Speaking...') _statusText = '';
                });
                _scheduleAutoRearmIfNeeded();
              }
            } else if (audioBytes != null && audioBytes.isNotEmpty) {
              unawaited(_playAudioBytes(audioBytes, audioCt));
            } else if (audioUrl != null && audioUrl.isNotEmpty) {
              unawaited(_fetchAndPlayAudio(audioUrl, audioCt));
            } else {
              setState(() {
                _state = _VoiceSessionState.idle;
              });
              _scheduleAutoRearmIfNeeded();
            }
            break;
          case 'error':
            _clearAudioQueue();
            setState(() {
              _state = _VoiceSessionState.error;
              _errorText = event.error ?? 'Voice turn failed';
              _statusText = '';
            });
            break;
        }
      },
      onError: (Object err) {
        if (!mounted || turnGen != _audioQueueGeneration) return;
        if (_waitingForCallback) return;
        _clearAudioQueue();
        setState(() {
          _state = _VoiceSessionState.error;
          _errorText = err.toString();
          _statusText = '';
        });
      },
    );
  }

  void _clearAudioQueue() {
    _audioQueueGeneration++;
    _audioQueue.clear();
    _drainingAudioQueue = false;
    _turnStreamFinished = true;
  }

  void _enqueueAudioChunk(_QueuedAudioChunk chunk, int generation) {
    if (generation != _audioQueueGeneration) return;
    _audioQueue.addLast(chunk);
    if (!_drainingAudioQueue) {
      unawaited(_drainAudioQueue(generation));
    }
  }

  Future<void> _drainAudioQueue(int generation) async {
    if (_drainingAudioQueue) return;
    _drainingAudioQueue = true;
    try {
      while (_audioQueue.isNotEmpty) {
        if (!mounted || generation != _audioQueueGeneration) return;
        final chunk = _audioQueue.removeFirst();
        if (_state != _VoiceSessionState.speaking) {
          setState(() {
            _state = _VoiceSessionState.speaking;
            _statusText = 'Speaking...';
          });
        }
        Uint8List? bytes = chunk.bytes;
        if ((bytes == null || bytes.isEmpty) && chunk.audioUrl != null && chunk.audioUrl!.isNotEmpty) {
          try {
            final fetcher = widget.audioFetcher ?? ExternalAgentsApi.fetchVoiceAudioBytes;
            bytes = await fetcher(chunk.audioUrl!);
          } catch (_) {
            bytes = null;
          }
        }
        if (!mounted || generation != _audioQueueGeneration) return;
        if (bytes != null && bytes.isNotEmpty) {
          await _playSingleAudioBytes(bytes, chunk.contentType);
        }
      }
    } finally {
      if (generation == _audioQueueGeneration) {
        _drainingAudioQueue = false;
        if (_audioQueue.isNotEmpty && mounted) {
          unawaited(_drainAudioQueue(generation));
        } else if (_turnStreamFinished && mounted && _state == _VoiceSessionState.speaking) {
          setState(() {
            _state = _VoiceSessionState.idle;
            if (_statusText == 'Speaking...') _statusText = '';
          });
          _scheduleAutoRearmIfNeeded();
        }
      }
    }
  }

  static const _voiceAndroidAudioAttributes = AndroidAudioAttributes(
    contentType: AndroidAudioContentType.speech,
    usage: AndroidAudioUsage.media,
  );

  static const _voiceAudioSessionConfiguration = AudioSessionConfiguration(
    avAudioSessionCategory: AVAudioSessionCategory.playback,
    avAudioSessionMode: AVAudioSessionMode.spokenAudio,
    androidAudioAttributes: _voiceAndroidAudioAttributes,
    androidAudioFocusGainType: AndroidAudioFocusGainType.gain,
    androidWillPauseWhenDucked: false,
  );

  Future<AudioPlayer> _ensureAudioPlayer() async {
    try {
      final session = await AudioSession.instance;
      if (!session.isConfigured) {
        await session.configure(_voiceAudioSessionConfiguration);
      }
    } catch (_) {}

    final existing = _audioPlayer;
    if (existing != null) return existing;

    // Disable automatic AudioSession attribute propagation so a late session
    // configure event never calls ExoPlayer.setAudioAttributes mid-playback and
    // tears down the AudioTrack on short first-turn clips.
    final player = AudioPlayer(androidApplyAudioAttributes: false);
    _audioPlayer = player;
    try {
      await player.setAndroidAudioAttributes(_voiceAndroidAudioAttributes);
    } catch (_) {}
    return player;
  }

  Future<void> _playWithJustAudio(Uint8List bytes, String contentType) async {
    final ext = contentType.toLowerCase().contains('wav') ? 'wav' : 'mp3';
    final tempDir = await getTemporaryDirectory();
    final file = File('${tempDir.path}/remind_voice_${DateTime.now().microsecondsSinceEpoch}.$ext');
    await file.writeAsBytes(bytes, flush: true);
    final player = await _ensureAudioPlayer();
    try {
      if (player.playing) {
        await player.pause();
      }
      await player.setFilePath(file.path);
      await player.play();
      if (player.playing) {
        await Future<void>.delayed(const Duration(milliseconds: 220));
        if (player.playing) {
          await player.pause();
        }
      }
    } catch (_) {
      try {
        await player.stop();
      } catch (_) {}
      rethrow;
    } finally {
      if (await file.exists()) {
        unawaited(file.delete());
      }
    }
  }

  Future<void> _playSingleAudioBytes(Uint8List bytes, String contentType) async {
    try {
      if (widget.audioPlayerCallback != null) {
        await widget.audioPlayerCallback!(bytes, contentType);
      } else {
        await _playWithJustAudio(bytes, contentType);
      }
    } catch (_) {
      // Reply text is already visible even if audio playback fails.
    }
  }

  void _detachToBackground() {
    if (_state != _VoiceSessionState.thinking) return;
    _rearmTimer?.cancel();
    _callActive = false;
    _lastTurnDelegated = true;
    _waitingForCallback = true;
    _turnSub?.cancel();
    _turnSub = null;
    _activeHttpClient?.close();
    _activeHttpClient = null;
    _startCallbackPolling();
    setState(() {
      _state = _VoiceSessionState.idle;
      _statusText = 'Working in background · I will let you know when ready';
    });
  }

  void _scheduleAutoRearmIfNeeded() {
    if (!mounted) return;
    if (!_callActive ||
        _inputMode != PhoneVoiceInputMode.handsFreeVad ||
        _lastTurnDelegated ||
        _readyCallback != null) {
      return;
    }
    _rearmTimer?.cancel();
    _rearmTimer = Timer(const Duration(milliseconds: 350), () {
      if (mounted &&
          _callActive &&
          _state == _VoiceSessionState.idle &&
          _inputMode == PhoneVoiceInputMode.handsFreeVad &&
          !_lastTurnDelegated &&
          _readyCallback == null) {
        unawaited(_startListening(fromAutoRearm: true));
      }
    });
  }

  void _startCallbackPolling() {
    _callbackPollTimer?.cancel();
    _callbackPollTicks = 0;
    _callbackPollTimer = Timer.periodic(widget.callbackPollInterval, (_) {
      _callbackPollTicks++;
      if (_callbackPollTicks > 45) {
        _callbackPollTimer?.cancel();
        return;
      }
      unawaited(_checkPendingCallbacksOnce());
    });
  }

  Future<void> _checkPendingCallbacksOnce() async {
    try {
      final fetcher = widget.pendingRingsFetcher ?? ExternalAgentsApi.listPendingRings;
      final rings = await fetcher();
      if (!mounted) return;
      for (final ring in rings) {
        if (ring.agentId == widget.agent.id && ring.isCallbackReady && !_seenRingIds.contains(ring.id)) {
          _seenRingIds.add(ring.id);
          _callbackPollTimer?.cancel();
          setState(() {
            _waitingForCallback = false;
            _readyCallback = ring;
            _replyText = ring.replyText ?? ring.message;
            _statusText = '${widget.agent.displayName} finished';
          });
          widget.messageProvider?.refreshMessages();
          break;
        }
      }
    } catch (_) {}
  }

  Future<void> _playReadyCallback(ExternalAgentRing ring) async {
    final ack = widget.ringAckCallback ?? ExternalAgentsApi.ackRing;
    unawaited(ack(ring.id, dismiss: false));
    _lastTurnDelegated = false;
    _callActive = _inputMode == PhoneVoiceInputMode.handsFreeVad;
    setState(() {
      _readyCallback = null;
      _replyText = ring.replyText ?? ring.message;
    });
    if (ring.audioUrl != null && ring.audioUrl!.isNotEmpty) {
      await _fetchAndPlayAudio(ring.audioUrl!, ring.audioContentType ?? 'audio/mpeg');
    } else if (_callActive && _inputMode == PhoneVoiceInputMode.handsFreeVad) {
      await _startListening(fromAutoRearm: true);
    } else {
      _scheduleAutoRearmIfNeeded();
    }
  }

  Future<void> _dismissReadyCallback(ExternalAgentRing ring) async {
    final ack = widget.ringAckCallback ?? ExternalAgentsApi.ackRing;
    unawaited(ack(ring.id, dismiss: true));
    setState(() {
      _readyCallback = null;
    });
    widget.messageProvider?.refreshMessages();
  }

  Future<void> _fetchAndPlayAudio(String audioUrl, String contentType) async {
    if (!mounted) return;
    setState(() {
      _state = _VoiceSessionState.speaking;
      _statusText = 'Speaking...';
    });
    try {
      final fetcher = widget.audioFetcher ?? ExternalAgentsApi.fetchVoiceAudioBytes;
      final bytes = await fetcher(audioUrl);
      if (!mounted) return;
      await _playAudioBytes(bytes, contentType);
    } catch (_) {
      if (mounted && _state == _VoiceSessionState.speaking) {
        setState(() {
          _state = _VoiceSessionState.idle;
          if (_statusText == 'Speaking...') _statusText = '';
        });
        _scheduleAutoRearmIfNeeded();
      }
    }
  }

  Future<void> _playAudioBytes(Uint8List bytes, String contentType) async {
    if (!mounted) return;
    if (_state != _VoiceSessionState.speaking) {
      setState(() {
        _state = _VoiceSessionState.speaking;
        _statusText = 'Speaking...';
      });
    }
    try {
      if (widget.audioPlayerCallback != null) {
        await widget.audioPlayerCallback!(bytes, contentType);
      } else {
        await _playWithJustAudio(bytes, contentType);
      }
    } catch (_) {
      // Reply text is already visible even if audio playback fails.
    } finally {
      if (mounted && _state == _VoiceSessionState.speaking) {
        setState(() {
          _state = _VoiceSessionState.idle;
          if (_statusText == 'Speaking...') _statusText = '';
        });
        _scheduleAutoRearmIfNeeded();
      }
    }
  }

  Future<void> _stopAudioPlayback({bool endCall = true}) async {
    _rearmTimer?.cancel();
    _clearAudioQueue();
    if (endCall) {
      _callActive = false;
    }
    try {
      await _audioPlayer?.stop();
    } catch (_) {}
    if (mounted && _state == _VoiceSessionState.speaking) {
      setState(() {
        _state = _VoiceSessionState.idle;
        _statusText = '';
      });
    }
  }

  Future<void> _interruptAndListen() async {
    await _stopAudioPlayback(endCall: false);
    if (mounted) {
      await _startListening();
    }
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.paddingOf(context).bottom;
    final accentColor = switch (_state) {
      _VoiceSessionState.listening => OmiColors.cyber,
      _VoiceSessionState.thinking => const Color(0xFFFFB74D),
      _VoiceSessionState.speaking => const Color(0xFF28F5A0),
      _VoiceSessionState.error => OmiColors.danger,
      _VoiceSessionState.idle => OmiColors.cyber,
    };

    return SafeArea(
      top: false,
      child: Padding(
        padding: EdgeInsets.fromLTRB(20, 14, 20, 20 + bottomInset),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                IconButton(
                  key: const ValueKey('voice_sheet_close'),
                  icon: const Icon(Icons.close_rounded),
                  color: OmiColors.textSecondary,
                  onPressed: () => Navigator.of(context).pop(),
                ),
                Expanded(
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      ExternalAgentAvatar(agent: widget.agent, size: 22),
                      const SizedBox(width: 8),
                      Flexible(
                        child: Text(
                          widget.agent.displayName,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: OmiType.callout.copyWith(fontWeight: FontWeight.w600),
                        ),
                      ),
                    ],
                  ),
                ),
                GestureDetector(
                  key: const ValueKey('voice_sheet_mode_toggle'),
                  onTap: _toggleInputMode,
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                    decoration: BoxDecoration(
                      color: OmiColors.surface2,
                      borderRadius: OmiRadius.pillAll,
                      border: Border.all(color: OmiColors.border),
                    ),
                    child: Text(
                      _inputMode.label,
                      style: OmiType.caption.copyWith(
                        color: _inputMode == PhoneVoiceInputMode.handsFreeVad
                            ? OmiColors.cyber
                            : OmiColors.textPrimary,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 18),
            if (_readyCallback != null) ...[
              _CallbackReadyBanner(
                ring: _readyCallback!,
                onPlay: () => _playReadyCallback(_readyCallback!),
                onReadInChat: () {
                  unawaited(_dismissReadyCallback(_readyCallback!));
                  Navigator.of(context).pop();
                },
              ),
              const SizedBox(height: 16),
            ],
            Center(
              child: AnimatedContainer(
                duration: const Duration(milliseconds: 120),
                padding: EdgeInsets.all(6 + (_amplitude * 10)),
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  border: Border.all(
                    color: accentColor.withValues(alpha: _state == _VoiceSessionState.idle ? 0.35 : 0.9),
                    width: 2.5,
                  ),
                ),
                child: ExternalAgentAvatar(agent: widget.agent, size: 78),
              ),
            ),
            const SizedBox(height: 14),
            if (_statusText.isNotEmpty)
              Text(
                _statusText,
                textAlign: TextAlign.center,
                style: OmiType.footnote.copyWith(color: accentColor, fontWeight: FontWeight.w600),
              ),
            if (_errorText != null)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: Text(
                  _errorText!,
                  textAlign: TextAlign.center,
                  style: OmiType.footnote.copyWith(color: OmiColors.danger),
                ),
              ),
            if (_transcript.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 10),
                child: Text(
                  '"$_transcript"',
                  textAlign: TextAlign.center,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: OmiType.footnote.copyWith(color: OmiColors.textTertiary),
                ),
              ),
            if (_replyText.isNotEmpty)
              Container(
                margin: const EdgeInsets.only(top: 12),
                padding: const EdgeInsets.all(14),
                constraints: const BoxConstraints(maxHeight: 160),
                decoration: BoxDecoration(
                  color: OmiColors.surface2,
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(color: OmiColors.border),
                ),
                child: SingleChildScrollView(
                  child: Text(
                    _replyText,
                    style: OmiType.body.copyWith(color: OmiColors.textPrimary),
                  ),
                ),
              ),
            const SizedBox(height: 20),
            _buildPrimaryControls(accentColor),
          ],
        ),
      ),
    );
  }

  Widget _buildPrimaryControls(Color accentColor) {
    if (_state == _VoiceSessionState.thinking) {
      return Row(
        children: [
          if (!widget.agent.isBuiltInRemind) ...[
            Expanded(
              flex: 3,
              child: OutlinedButton(
                key: const ValueKey('voice_sheet_detach'),
                onPressed: _detachToBackground,
                style: OutlinedButton.styleFrom(
                  foregroundColor: OmiColors.cyber,
                  side: BorderSide(color: OmiColors.cyber),
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
                ),
                child: const Text('Work in background'),
              ),
            ),
            const SizedBox(width: 10),
          ],
          Expanded(
            flex: 2,
            child: OutlinedButton(
              key: const ValueKey('voice_sheet_cancel'),
              onPressed: () {
                _turnSub?.cancel();
                _activeHttpClient?.close();
                setState(() {
                  _state = _VoiceSessionState.idle;
                  _statusText = '';
                });
              },
              style: OutlinedButton.styleFrom(
                foregroundColor: OmiColors.textSecondary,
                side: BorderSide(color: OmiColors.border),
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
              ),
              child: const Text('Cancel'),
            ),
          ),
        ],
      );
    }

    if (_state == _VoiceSessionState.speaking) {
      return Row(
        children: [
          Expanded(
            flex: 3,
            child: ElevatedButton.icon(
              key: const ValueKey('voice_sheet_interrupt'),
              onPressed: () => unawaited(_interruptAndListen()),
              icon: const Icon(Icons.mic_rounded),
              label: const Text('Interrupt & speak'),
              style: ElevatedButton.styleFrom(
                backgroundColor: const Color(0xFF28F5A0).withValues(alpha: 0.16),
                foregroundColor: const Color(0xFF28F5A0),
                side: const BorderSide(color: Color(0xFF28F5A0)),
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
              ),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            flex: 2,
            child: OutlinedButton(
              key: const ValueKey('voice_sheet_stop_speaking'),
              onPressed: () => unawaited(_stopAudioPlayback(endCall: true)),
              style: OutlinedButton.styleFrom(
                foregroundColor: OmiColors.danger,
                side: BorderSide(color: OmiColors.danger.withValues(alpha: 0.8)),
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
              ),
              child: const Text('End call'),
            ),
          ),
        ],
      );
    }

    if (_inputMode == PhoneVoiceInputMode.walkieTalkie) {
      // Use raw pointer events so holding past kLongPressTimeout (500ms) never triggers
      // a competing TapGestureRecognizer cancel that truncates the start of the utterance.
      return Listener(
        key: const ValueKey('voice_sheet_hold_button'),
        behavior: HitTestBehavior.opaque,
        onPointerDown: (_) => unawaited(_startListening()),
        onPointerUp: (_) => unawaited(_finishListeningAndSend()),
        onPointerCancel: (_) => unawaited(_cancelListening()),
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 16),
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: _state == _VoiceSessionState.listening
                ? accentColor.withValues(alpha: 0.22)
                : OmiColors.surface2,
            borderRadius: OmiRadius.pillAll,
            border: Border.all(color: accentColor, width: 1.5),
          ),
          child: Text(
            _state == _VoiceSessionState.listening ? 'Release to send' : 'Hold to talk',
            style: OmiType.callout.copyWith(color: accentColor, fontWeight: FontWeight.w600),
          ),
        ),
      );
    }

    final isListening = _state == _VoiceSessionState.listening;
    if (isListening && _speechDetected) {
      return Row(
        children: [
          Expanded(
            flex: 3,
            child: ElevatedButton.icon(
              key: const ValueKey('voice_sheet_talk_button'),
              onPressed: () => unawaited(_finishListeningAndSend()),
              icon: const Icon(Icons.send_rounded),
              label: const Text('Send now'),
              style: ElevatedButton.styleFrom(
                backgroundColor: accentColor.withValues(alpha: 0.22),
                foregroundColor: accentColor,
                side: BorderSide(color: accentColor, width: 1.5),
                padding: const EdgeInsets.symmetric(vertical: 15),
                shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
              ),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            flex: 2,
            child: OutlinedButton(
              key: const ValueKey('voice_sheet_end_call'),
              onPressed: () => unawaited(_cancelListening()),
              style: OutlinedButton.styleFrom(
                foregroundColor: OmiColors.danger,
                side: BorderSide(color: OmiColors.danger.withValues(alpha: 0.8)),
                padding: const EdgeInsets.symmetric(vertical: 15),
                shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
              ),
              child: const Text('End'),
            ),
          ),
        ],
      );
    }

    return ElevatedButton.icon(
      key: const ValueKey('voice_sheet_talk_button'),
      onPressed: () {
        if (!isListening) {
          unawaited(_startListening());
        } else {
          unawaited(_cancelListening());
        }
      },
      icon: Icon(isListening ? Icons.call_end_rounded : Icons.call_rounded),
      label: Text(isListening ? 'End call' : 'Call'),
      style: ElevatedButton.styleFrom(
        backgroundColor: isListening ? OmiColors.danger.withValues(alpha: 0.16) : OmiColors.surface2,
        foregroundColor: isListening ? OmiColors.danger : accentColor,
        side: BorderSide(color: isListening ? OmiColors.danger : accentColor, width: 1.5),
        padding: const EdgeInsets.symmetric(vertical: 15),
        shape: const RoundedRectangleBorder(borderRadius: OmiRadius.pillAll),
      ),
    );
  }
}

class _CallbackReadyBanner extends StatelessWidget {
  const _CallbackReadyBanner({
    required this.ring,
    required this.onPlay,
    required this.onReadInChat,
  });

  final ExternalAgentRing ring;
  final VoidCallback onPlay;
  final VoidCallback onReadInChat;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: const ValueKey('voice_sheet_callback_banner'),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: OmiColors.surface2,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFF28F5A0).withValues(alpha: 0.7)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            ring.title,
            style: OmiType.footnote.copyWith(
              color: const Color(0xFF28F5A0),
              fontWeight: FontWeight.w700,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            ring.message,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: OmiType.footnote.copyWith(color: OmiColors.textPrimary),
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              Expanded(
                child: ElevatedButton.icon(
                  key: const ValueKey('voice_sheet_callback_play'),
                  onPressed: onPlay,
                  icon: const Icon(Icons.volume_up_rounded, size: 18),
                  label: const Text('Play voice'),
                  style: ElevatedButton.styleFrom(
                    backgroundColor: const Color(0xFF28F5A0).withValues(alpha: 0.18),
                    foregroundColor: const Color(0xFF28F5A0),
                    padding: const EdgeInsets.symmetric(vertical: 8),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              OutlinedButton(
                key: const ValueKey('voice_sheet_callback_chat'),
                onPressed: onReadInChat,
                style: OutlinedButton.styleFrom(
                  foregroundColor: OmiColors.textSecondary,
                  side: BorderSide(color: OmiColors.border),
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                ),
                child: const Text('Read in chat'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}
