import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:omi/backend/http/api/external_agents.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/pages/chat/external_agent_voice_sheet.dart';
import 'package:omi/services/services.dart';

class _FakeMicRecorder implements IMicRecorderService {
  Function(Uint8List bytes)? onBytes;
  bool started = false;
  bool stopped = false;
  int startCount = 0;
  int stopCount = 0;

  @override
  Future<void> start({
    required Function(Uint8List bytes) onByteReceived,
    Function()? onRecording,
    Function()? onStop,
    Function()? onInitializing,
    Function()? onStalled,
    Function(bool began)? onInterruption,
  }) async {
    started = true;
    stopped = false;
    startCount++;
    onBytes = onByteReceived;
    onRecording?.call();
  }

  @override
  Future<void> startBatch({
    Function()? onStop,
    Function(bool began)? onInterruption,
    Function()? onBatchStalled,
    Function(String code, String message)? onError,
  }) async {}

  @override
  void stop() {
    stopped = true;
    started = false;
    stopCount++;
  }

  @override
  void probeStallAfterForeground() {}

  void pushLoudSpeechPcm({int bytesLength = 6400}) {
    final buf = ByteData(bytesLength);
    for (int i = 0; i < bytesLength - 1; i += 2) {
      buf.setInt16(i, 12000, Endian.little);
    }
    onBytes?.call(buf.buffer.asUint8List());
  }
}

void main() {
  const gaia = ExternalAgent(
    id: 'agent_gaia',
    name: 'Gaia',
    adapter: ExternalAgentAdapter.remindAgent,
    endpointUrl: 'https://agent.example.test',
    isDefault: true,
    threadMode: ExternalAgentThreadMode.dedicated,
  );

  test('PhoneVoiceVadDetector detects speech and auto-sends after trailing silence', () {
    final vad = PhoneVoiceVadDetector(
      minSpeechMs: 180,
      trailingSilenceMs: 1200,
      noSpeechTimeoutMs: 6000,
      minTotalDurationMs: 600,
    );
    var t = 0;
    for (int i = 0; i < 6; i++) {
      t += 50;
      expect(vad.onFrame(0.02, t), PhoneVoiceVadDecision.continueListening);
    }
    expect(vad.hasDetectedSpeech, isFalse);

    for (int i = 0; i < 10; i++) {
      t += 50;
      expect(vad.onFrame(0.30, t), PhoneVoiceVadDecision.continueListening);
    }
    expect(vad.hasDetectedSpeech, isTrue);

    for (int i = 0; i < 23; i++) {
      t += 50;
      expect(vad.onFrame(0.02, t), PhoneVoiceVadDecision.continueListening);
    }
    t += 50;
    expect(vad.onFrame(0.02, t), PhoneVoiceVadDecision.autoSend);
  });

  testWidgets('ExternalAgentVoiceSheet toggles AUTO/HOLD and plays live voice reply', (tester) async {
    final mic = _FakeMicRecorder();
    var playedAudioBytes = 0;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            autoStartOnOpen: false,
            micOverride: mic,
            pendingRingsFetcher: () async => const [],
            voiceTurnRunner: ({
              required String agentId,
              required Uint8List wavBytes,
              String? chatSessionId,
              http.Client? client,
            }) {
              expect(agentId, 'agent_gaia');
              expect(wavBytes.length, greaterThan(44));
              return Stream<ExternalAgentVoiceTurnEvent>.fromIterable(const [
                ExternalAgentVoiceTurnEvent(type: 'transcript', transcript: 'What is on my calendar?'),
                ExternalAgentVoiceTurnEvent(type: 'audio', audioUrl: '/v1/external-agents/agent_gaia/voice-audio/1'),
                ExternalAgentVoiceTurnEvent(
                  type: 'done',
                  transcript: 'What is on my calendar?',
                  replyText: 'You have a 2 PM design review.',
                  audioUrl: '/v1/external-agents/agent_gaia/voice-audio/1',
                ),
              ]);
            },
            audioFetcher: (_) async => Uint8List.fromList([1, 2, 3, 4]),
            audioPlayerCallback: (bytes, _) async {
              playedAudioBytes = bytes.length;
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('AUTO'), findsOneWidget);
    expect(find.text('Call'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('voice_sheet_mode_toggle')));
    await tester.pump();
    expect(find.text('HOLD'), findsOneWidget);
    expect(find.text('Hold to talk'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('voice_sheet_mode_toggle')));
    await tester.pump();
    expect(find.text('AUTO'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump();
    expect(mic.started, isTrue);

    mic.pushLoudSpeechPcm();
    await tester.pump(const Duration(milliseconds: 250));
    mic.pushLoudSpeechPcm();
    await tester.pump();

    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump(const Duration(milliseconds: 100));

    expect(find.text('"What is on my calendar?"'), findsOneWidget);
    expect(find.text('You have a 2 PM design review.'), findsOneWidget);
    expect(playedAudioBytes, 4);

    // Continuous AUTO call loop automatically re-arms the mic after playback ends.
    await tester.pump(const Duration(milliseconds: 450));
    expect(mic.started, isTrue);
    expect(find.text('End call'), findsOneWidget);
  });

  testWidgets('ExternalAgentVoiceSheet shows callback_ready banner and plays audio on tap', (tester) async {
    var ackedId = '';
    var playedCallback = false;
    const callbackRing = ExternalAgentRing(
      id: 'ring_cb_1',
      agentId: 'agent_gaia',
      agentName: 'Gaia',
      reason: 'callback_ready',
      title: 'Gaia is ready',
      message: 'Research finished with 3 options.',
      audioUrl: '/v1/external-agents/agent_gaia/voice-audio/cb1',
      audioContentType: 'audio/mpeg',
      replyText: 'Research finished with 3 options ready to review.',
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            autoStartOnOpen: false,
            micOverride: _FakeMicRecorder(),
            pendingRingsFetcher: () async => [callbackRing],
            ringAckCallback: (id, {bool dismiss = false}) async {
              ackedId = id;
            },
            audioFetcher: (_) async => Uint8List.fromList([9, 8, 7]),
            audioPlayerCallback: (_, __) async {
              playedCallback = true;
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('voice_sheet_callback_banner')), findsOneWidget);
    expect(find.text('Gaia is ready'), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('voice_sheet_callback_play')));
    await tester.pumpAndSettle();

    expect(ackedId, 'ring_cb_1');
    expect(playedCallback, isTrue);
    expect(find.text('Research finished with 3 options ready to review.'), findsOneWidget);
  });

  testWidgets('ExternalAgentVoiceSheet auto-plays initialIncomingRing and re-arms AUTO mic', (tester) async {
    final mic = _FakeMicRecorder();
    var ackedId = '';
    var playedBytes = 0;
    const incomingRing = ExternalAgentRing(
      id: 'ring_call_1',
      agentId: 'agent_gaia',
      agentName: 'Atlas',
      reason: 'callback_ready',
      title: 'Quick check-in',
      message: 'Server disk is at 91 percent. Want me to clean up old images?',
      audioUrl: '/v1/external-agents/agent_gaia/voice-audio/call1',
      audioContentType: 'audio/mpeg',
      replyText: 'Server disk is at 91 percent. Want me to clean up old images?',
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            initialIncomingRing: incomingRing,
            autoStartOnOpen: false,
            micOverride: mic,
            ringAckCallback: (id, {bool dismiss = false}) async {
              ackedId = id;
            },
            audioFetcher: (_) async => Uint8List.fromList([1, 2, 3, 4, 5]),
            audioPlayerCallback: (bytes, _) async {
              playedBytes = bytes.length;
            },
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));

    expect(ackedId, 'ring_call_1');
    expect(playedBytes, 5);
    expect(find.text('Server disk is at 91 percent. Want me to clean up old images?'), findsOneWidget);
    expect(mic.started, isTrue);
  });

  test('ExternalAgentsApi.resolveSafeVoiceAudioUrl blocks cross-origin and invalid paths', () {
    expect(
      ExternalAgentsApi.resolveSafeVoiceAudioUrl(
        '/v1/external-agents/agent_gaia/voice-audio/clip_1',
        apiBaseUrl: 'https://remind.example.com/',
      ),
      'https://remind.example.com/v1/external-agents/agent_gaia/voice-audio/clip_1',
    );
    expect(
      () => ExternalAgentsApi.resolveSafeVoiceAudioUrl(
        'https://attacker.example.com/steal.mp3',
        apiBaseUrl: 'https://remind.example.com/',
      ),
      throwsA(isA<ExternalAgentApiException>()),
    );
    expect(
      () => ExternalAgentsApi.resolveSafeVoiceAudioUrl(
        '/v1/other/endpoint',
        apiBaseUrl: 'https://remind.example.com/',
      ),
      throwsA(isA<ExternalAgentApiException>()),
    );
  });

  testWidgets('ExternalAgentVoiceSheet HOLD button stays recording past 500ms without restarting mic', (tester) async {
    final mic = _FakeMicRecorder();
    var sentTurns = 0;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            autoStartOnOpen: false,
            micOverride: mic,
            pendingRingsFetcher: () async => const [],
            voiceTurnRunner: ({
              required String agentId,
              required Uint8List wavBytes,
              String? chatSessionId,
              http.Client? client,
            }) {
              sentTurns++;
              return Stream<ExternalAgentVoiceTurnEvent>.fromIterable(const [
                ExternalAgentVoiceTurnEvent(type: 'done', transcript: 'Hello', replyText: 'Hi!'),
              ]);
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const ValueKey('voice_sheet_mode_toggle')));
    await tester.pump();
    expect(find.text('HOLD'), findsOneWidget);

    final holdCenter = tester.getCenter(find.byKey(const ValueKey('voice_sheet_hold_button')));
    final gesture = await tester.startGesture(holdCenter);
    await tester.pump(const Duration(milliseconds: 50));
    expect(mic.startCount, 1);
    expect(mic.stopCount, 0);

    // Hold past Flutter's 500ms kLongPressTimeout — mic must NOT cancel or restart.
    mic.pushLoudSpeechPcm();
    await tester.pump(const Duration(milliseconds: 700));
    expect(mic.started, isTrue);
    expect(mic.startCount, 1);
    expect(mic.stopCount, 0);

    await gesture.up();
    await tester.pumpAndSettle();
    expect(mic.stopCount, 1);
    expect(sentTurns, 1);
  });

  testWidgets('ExternalAgentVoiceSheet still arms mic for 2-way call when incoming ring audio fails', (tester) async {
    final mic = _FakeMicRecorder();
    String? ackedId;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            autoStartOnOpen: false,
            micOverride: mic,
            initialIncomingRing: const ExternalAgentRing(
              id: 'ring_call_err',
              agentId: 'agent_gaia',
              agentName: 'Gaia',
              reason: 'callback_ready',
              title: 'Quick check-in',
              message: 'Checking in on your calendar.',
              audioUrl: '/v1/external-agents/agent_gaia/voice-audio/expired',
              audioContentType: 'audio/mpeg',
              replyText: 'Checking in on your calendar.',
            ),
            audioFetcher: (_) async => throw const ExternalAgentApiException('Audio expired', statusCode: 404),
            ringAckCallback: (id, {bool dismiss = false}) async {
              ackedId = id;
            },
          ),
        ),
      ),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));

    expect(ackedId, 'ring_call_err');
    expect(find.text('Checking in on your calendar.'), findsOneWidget);
    expect(mic.started, isTrue);
  });

  testWidgets('ExternalAgentVoiceSheet plays streamed audio chunks sequentially before done', (tester) async {
    final mic = _FakeMicRecorder();
    final streamCtrl = StreamController<ExternalAgentVoiceTurnEvent>();
    final playedChunks = <int>[];
    final chunk0Started = Completer<void>();
    final finishChunk0 = Completer<void>();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: gaia,
            autoStartOnOpen: false,
            micOverride: mic,
            pendingRingsFetcher: () async => const [],
            voiceTurnRunner: ({
              required String agentId,
              required Uint8List wavBytes,
              String? chatSessionId,
              http.Client? client,
            }) =>
                streamCtrl.stream,
            audioPlayerCallback: (bytes, _) async {
              playedChunks.add(bytes.first);
              if (bytes.first == 10) {
                chunk0Started.complete();
                await finishChunk0.future;
              }
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump();
    mic.pushLoudSpeechPcm();
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump();

    streamCtrl.add(const ExternalAgentVoiceTurnEvent(type: 'transcript', transcript: 'Check tomorrow'));
    streamCtrl.add(
      ExternalAgentVoiceTurnEvent(
        type: 'audio_chunk',
        chunkIndex: 0,
        chunkText: 'First sentence.',
        audioBytes: Uint8List.fromList([10, 11]),
        audioContentType: 'audio/mpeg',
        isFinalChunk: false,
      ),
    );
    await tester.pump();
    await chunk0Started.future;
    expect(playedChunks, [10]);
    expect(mic.started, isFalse);

    // Chunk 1 and done arrive while chunk 0 is still playing.
    streamCtrl.add(
      ExternalAgentVoiceTurnEvent(
        type: 'audio_chunk',
        chunkIndex: 1,
        chunkText: 'Second sentence.',
        audioBytes: Uint8List.fromList([20, 21]),
        audioContentType: 'audio/mpeg',
        isFinalChunk: true,
      ),
    );
    streamCtrl.add(
      const ExternalAgentVoiceTurnEvent(
        type: 'done',
        transcript: 'Check tomorrow',
        replyText: 'First sentence. Second sentence.',
        streamedAudioChunks: 2,
      ),
    );
    await streamCtrl.close();
    await tester.pump();

    // Release chunk 0 -> chunk 1 plays -> AUTO mic re-arms after chunk 1 completes.
    finishChunk0.complete();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 400));

    expect(playedChunks, [10, 20]);
    expect(find.text('First sentence. Second sentence.'), findsOneWidget);
    expect(mic.started, isTrue);
  });

  testWidgets('ExternalAgentVoiceSheet supports built-in reMIND and hides detach button', (tester) async {
    final mic = _FakeMicRecorder();
    final streamCtrl = StreamController<ExternalAgentVoiceTurnEvent>();
    String? calledAgentId;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: ExternalAgentVoiceSheet(
            agent: ExternalAgent.builtInRemind,
            autoStartOnOpen: false,
            micOverride: mic,
            pendingRingsFetcher: () async => const [],
            voiceTurnRunner: ({
              required String agentId,
              required Uint8List wavBytes,
              String? chatSessionId,
              http.Client? client,
            }) {
              calledAgentId = agentId;
              return streamCtrl.stream;
            },
            audioPlayerCallback: (_, __) async {},
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('reMIND'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump();
    mic.pushLoudSpeechPcm();
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('voice_sheet_talk_button')));
    await tester.pump();

    expect(calledAgentId, ExternalAgent.builtInRemindId);
    expect(find.byKey(const ValueKey('voice_sheet_detach')), findsNothing);
    expect(find.byKey(const ValueKey('voice_sheet_cancel')), findsOneWidget);

    streamCtrl.add(const ExternalAgentVoiceTurnEvent(type: 'done', transcript: 'Hi', replyText: 'Hello from reMIND.'));
    await streamCtrl.close();
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 250));
    expect(find.text('Hello from reMIND.'), findsOneWidget);
  });
}
