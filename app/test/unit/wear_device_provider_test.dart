import 'dart:convert';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/wear_device_provider.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('WearDeviceProvider parses watch state JSON, propagates errors, and only suppresses Omi while recording', () {
    final provider = WearDeviceProvider();
    expect(provider.activeDevice, ActiveRecordingDevice.omi);
    expect(provider.isRecording, isFalse);
    expect(provider.isSuppressingOmi, isFalse);

    provider.setConnectedForTesting(true);
    provider.applyWatchStateJson(jsonEncode({
      'isRecording': true,
      'startedAtMs': 1700000000000,
      'voiceDetected': true,
      'pieceActive': true,
      'vadEnabled': true,
      'uploadOnlyOnCharger': true,
      'batteryPercent': 84,
      'isCharging': false,
      'queuedChunks': 2,
      'queuedBytes': 320000,
      'isSyncing': false,
      'lastError': '',
      'deviceName': 'Samsung SM-L705U',
    }));

    expect(provider.isRecording, isTrue);
    expect(provider.activeDevice, ActiveRecordingDevice.wear);
    expect(provider.isSuppressingOmi, isTrue);
    expect(provider.lastError, isNull);
    expect(provider.watchName, 'Samsung SM-L705U');
    expect(provider.batteryPercent, 84);
    expect(provider.uploadOnlyOnCharger, isTrue);
    expect(provider.queuedChunks, 2);

    // Stopping watch recording clears Omi suppression even before fallback.
    provider.applyWatchStateJson(jsonEncode({
      'isRecording': false,
      'queuedChunks': 2,
      'lastError': 'Tap watch notification to start mic',
    }));
    expect(provider.isRecording, isFalse);
    expect(provider.isSuppressingOmi, isFalse);
    expect(provider.lastError, 'Tap watch notification to start mic');

    // Stopping watch recording auto-falls back to Omi when Omi is connected.
    provider.handleWatchStopped(omiConnectedOverride: true);
    expect(provider.activeDevice, ActiveRecordingDevice.omi);
    expect(provider.isSuppressingOmi, isFalse);
  });

  test('WearDeviceProvider provisions companion refresh session once and re-provisions when forced', () async {
    const channel = MethodChannel('com.omi/wear_companion_test_provision');
    var storedRefresh = false;
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(
      channel,
      (MethodCall call) async {
        calls.add(call);
        if (call.method == 'hasCompanionRefreshToken') return storedRefresh;
        if (call.method == 'syncAuthContext') {
          final args = call.arguments as Map<dynamic, dynamic>;
          if ((args['refreshToken'] as String?)?.isNotEmpty == true) {
            storedRefresh = true;
          }
          return true;
        }
        return true;
      },
    );
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, null);
    });

    var companionMintCalls = 0;
    final provider = WearDeviceProvider(
      methodChannel: channel,
      isSupportedOverride: true,
      selfhostedAuthOverride: true,
      baseUrlProvider: () => 'https://example.invalid/',
      accessTokenProvider: () async => 'primary-access',
      companionSessionProvider: (token) async {
        companionMintCalls++;
        expect(token, 'primary-access');
        return SelfhostAuthSession(
          uid: 'user-1',
          accessToken: 'companion-access-$companionMintCalls',
          refreshToken: 'rt1.user-1.companion-$companionMintCalls',
          expirationTime: DateTime.now().add(const Duration(hours: 1)),
        );
      },
    );

    // Initial sync mints a companion session because Kotlin does not hold a refresh token yet.
    await provider.syncAuthContext();
    expect(companionMintCalls, 1);
    final firstSync = calls.last;
    expect(firstSync.method, 'syncAuthContext');
    expect((firstSync.arguments as Map)['accessToken'], 'companion-access-1');
    expect((firstSync.arguments as Map)['refreshToken'], 'rt1.user-1.companion-1');

    // Subsequent periodic sync does not churn/mint a new companion session.
    await provider.syncAuthContext();
    expect(companionMintCalls, 1);
    final steadySync = calls.last;
    expect(steadySync.method, 'syncAuthContext');
    expect((steadySync.arguments as Map).containsKey('refreshToken'), isFalse);

    // Forced refresh (e.g. after authNeeded) mints a fresh companion session.
    await provider.syncAuthContext(forceCompanionRefresh: true);
    expect(companionMintCalls, 2);
    final forcedSync = calls.last;
    expect((forcedSync.arguments as Map)['accessToken'], 'companion-access-2');
    expect((forcedSync.arguments as Map)['refreshToken'], 'rt1.user-1.companion-2');
  });

  test('WearDeviceProvider falls back to access token when server does not support companion sessions', () async {
    const channel = MethodChannel('com.omi/wear_companion_test_fallback');
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(
      channel,
      (MethodCall call) async {
        calls.add(call);
        if (call.method == 'hasCompanionRefreshToken') return false;
        return true;
      },
    );
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, null);
    });

    final provider = WearDeviceProvider(
      methodChannel: channel,
      isSupportedOverride: true,
      selfhostedAuthOverride: true,
      baseUrlProvider: () => 'https://example.invalid/',
      accessTokenProvider: () async => 'primary-access',
      companionSessionProvider: (_) async => null,
    );

    await provider.syncAuthContext();
    final syncCall = calls.last;
    expect(syncCall.method, 'syncAuthContext');
    expect((syncCall.arguments as Map)['accessToken'], 'primary-access');
    expect((syncCall.arguments as Map).containsKey('refreshToken'), isFalse);
  });

  test('WearDeviceProvider syncs Codec agents on ExternalAgentsProvider changes and deduplicates', () async {
    const channel = MethodChannel('com.omi/wear_companion_test_codec_sync');
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(
      channel,
      (MethodCall call) async {
        calls.add(call);
        return true;
      },
    );
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, null);
    });

    final now = DateTime.utc(2026, 12, 28);
    final agentA = ExternalAgent(
      id: 'agent-a',
      name: 'Alpha',
      adapter: ExternalAgentAdapter.remindAgent,
      endpointUrl: 'http://127.0.0.1:8765',
      isDefault: true,
      threadMode: ExternalAgentThreadMode.main,
      effectiveAvatarUrl: 'http://127.0.0.1:8765/avatar.png',
      avatarThumbnailPath: '/v1/external-agents/agent-a/avatar',
      effectiveVoiceId: 'af_heart',
      discovered: const ExternalAgentDiscoveredMetadata(
        displayName: 'Alpha',
        nativeTts: true,
      ),
      createdAt: now,
      updatedAt: now,
    );
    final agentB = ExternalAgent(
      id: 'agent-b',
      name: 'Beta',
      adapter: ExternalAgentAdapter.openai,
      endpointUrl: 'http://127.0.0.1:8766',
      isDefault: false,
      threadMode: ExternalAgentThreadMode.main,
      discovered: const ExternalAgentDiscoveredMetadata(displayName: 'Beta'),
      createdAt: now,
      updatedAt: now,
    );

    var remoteAgents = <ExternalAgent>[agentA];
    final agentsProvider = ExternalAgentsProvider(
      listAgents: ({bool refresh = false}) async => List<ExternalAgent>.from(remoteAgents),
      isSignedIn: () => true,
    );
    final wearProvider = WearDeviceProvider(
      methodChannel: channel,
      isSupportedOverride: true,
    );
    wearProvider.attachExternalAgentsProvider(agentsProvider);

    await agentsProvider.fetchAgents();
    await Future<void>.delayed(Duration.zero);
    expect(calls.where((c) => c.method == 'syncCodecAgents').length, 1);

    // Re-fetching the identical roster should not re-trigger redundant DataLayer writes.
    await agentsProvider.fetchAgents();
    await Future<void>.delayed(Duration.zero);
    expect(calls.where((c) => c.method == 'syncCodecAgents').length, 1);

    // Adding a second agent triggers a fresh Codec sync.
    remoteAgents = <ExternalAgent>[agentA, agentB];
    await agentsProvider.fetchAgents(refresh: true);
    await Future<void>.delayed(Duration.zero);
    expect(calls.where((c) => c.method == 'syncCodecAgents').length, 2);

    wearProvider.dispose();
  });

  test('WearDeviceProvider selecting phone mic stops watch and preserves phone selection', () async {
    const channel = MethodChannel('com.omi/wear_companion_test_phone_select');
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(
      channel,
      (MethodCall call) async {
        calls.add(call);
        if (call.method == 'getStatus') {
          return {'connected': true, 'nodeId': 'watch-1', 'nodeName': 'Galaxy Watch'};
        }
        return true;
      },
    );
    addTearDown(() {
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, null);
    });

    final provider = WearDeviceProvider(
      methodChannel: channel,
      isSupportedOverride: true,
    );
    provider.setConnectedForTesting(true);
    provider.applyWatchStateJson(jsonEncode({'isRecording': true}));
    expect(provider.activeDevice, ActiveRecordingDevice.wear);

    await provider.selectActiveDevice(ActiveRecordingDevice.phone);
    expect(provider.activeDevice, ActiveRecordingDevice.phone);
    expect(calls.any((c) => c.method == 'stopWatchRecording'), isTrue);

    // Watch stop confirmation and subsequent status refreshes must not overwrite phone selection.
    provider.applyWatchStateJson(jsonEncode({'isRecording': false}));
    provider.handleWatchStopped(omiConnectedOverride: true);
    await provider.refreshStatus();
    expect(provider.activeDevice, ActiveRecordingDevice.phone);

    provider.dispose();
  });
}
