import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/backend/schema/external_agent.dart';
import 'package:omi/env/env.dart';
import 'package:omi/providers/capture_provider.dart';
import 'package:omi/providers/conversation_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/services/auth/auth_token_result.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/utils/logger.dart';

enum ActiveRecordingDevice { omi, wear, phone }

class WearDeviceProvider extends ChangeNotifier {
  static const _defaultMethodChannel = MethodChannel('com.omi/wear_companion');
  static const _eventChannel = EventChannel('com.omi/wear_companion/events');
  static const _startTimeout = Duration(seconds: 6);

  WearDeviceProvider({
    MethodChannel? methodChannel,
    bool? isSupportedOverride,
    bool? selfhostedAuthOverride,
    String? Function()? baseUrlProvider,
    Future<String?> Function()? accessTokenProvider,
    Future<SelfhostAuthSession?> Function(String accessToken)? companionSessionProvider,
  })  : _methodChannel = methodChannel ?? _defaultMethodChannel,
        _isSupportedOverride = isSupportedOverride,
        _selfhostedAuthOverride = selfhostedAuthOverride,
        _baseUrlProvider = baseUrlProvider,
        _accessTokenProvider = accessTokenProvider,
        _companionSessionProvider = companionSessionProvider;

  final MethodChannel _methodChannel;
  final bool? _isSupportedOverride;
  final bool? _selfhostedAuthOverride;
  final String? Function()? _baseUrlProvider;
  final Future<String?> Function()? _accessTokenProvider;
  final Future<SelfhostAuthSession?> Function(String accessToken)? _companionSessionProvider;

  StreamSubscription<dynamic>? _eventSub;
  StreamSubscription<AuthUserSnapshot?>? _authStateSub;
  final StreamController<ExternalAgentRing> _incomingRingController =
      StreamController<ExternalAgentRing>.broadcast();
  Timer? _authRefreshTimer;
  Timer? _startConfirmTimer;
  CaptureProvider? _captureProvider;
  ConversationProvider? _conversationProvider;
  ExternalAgentsProvider? _externalAgentsProvider;
  String? _lastAuthUid;
  String? _lastSyncedAgentsSignature;

  bool _initialized = false;
  bool _isConnected = false;
  String _nodeId = '';
  String _watchName = '';
  int _batteryPercent = -1;
  bool _isCharging = false;
  bool _isRecording = false;
  bool _isStartingWatch = false;
  int _startedAtMs = 0;
  bool _voiceDetected = false;
  bool _pieceActive = false;
  bool _uploadOnlyOnCharger = false;
  bool _vadEnabled = true;
  bool _backgroundCallsEnabled = true;
  bool _configPendingSync = false;
  int _queuedChunks = 0;
  int _queuedBytes = 0;
  int _pendingInboxCount = 0;
  bool _isSyncing = false;
  int _lastSyncAtMs = 0;
  String? _lastError;
  ActiveRecordingDevice _activeDevice = ActiveRecordingDevice.omi;
  bool _pausedOmiForWear = false;

  bool get isSupported => _isSupportedOverride ?? (!kIsWeb && Platform.isAndroid);
  bool get _isSelfhostedAuth => _selfhostedAuthOverride ?? Env.selfhostedAuth;
  bool get isConnected => _isConnected;
  String get nodeId => _nodeId;
  String get watchName => _watchName.isEmpty ? 'Wear OS Watch' : _watchName;
  int get batteryPercent => _batteryPercent;
  bool get isCharging => _isCharging;
  bool get isRecording => _isRecording;
  bool get isStartingWatch => _isStartingWatch;
  int get startedAtMs => _startedAtMs;
  bool get voiceDetected => _voiceDetected;
  bool get pieceActive => _pieceActive;
  bool get uploadOnlyOnCharger => _uploadOnlyOnCharger;
  bool get vadEnabled => _vadEnabled;
  bool get backgroundCallsEnabled => _backgroundCallsEnabled;
  bool get configPendingSync => _configPendingSync;
  int get queuedChunks => _queuedChunks + _pendingInboxCount;
  int get watchQueuedChunks => _queuedChunks;
  int get pendingInboxCount => _pendingInboxCount;
  int get queuedBytes => _queuedBytes;
  bool get isSyncing => _isSyncing;
  int get lastSyncAtMs => _lastSyncAtMs;
  String? get lastError => _lastError;
  ActiveRecordingDevice get activeDevice => _activeDevice;
  Stream<ExternalAgentRing> get incomingRingStream => _incomingRingController.stream;
  // Only suppress Omi when the watch is confirmed recording or actively holding Omi paused.
  bool get isSuppressingOmi => _pausedOmiForWear || (_isConnected && _isRecording);

  void clearError() {
    if (_lastError == null) return;
    _lastError = null;
    notifyListeners();
  }

  void attachExternalAgentsProvider(ExternalAgentsProvider externalAgents) {
    if (identical(_externalAgentsProvider, externalAgents)) return;
    _externalAgentsProvider?.removeListener(_onExternalAgentsChanged);
    _externalAgentsProvider = externalAgents;
    _externalAgentsProvider?.addListener(_onExternalAgentsChanged);
    _onExternalAgentsChanged();
  }

  void bindProviders(
    CaptureProvider capture,
    ConversationProvider conversations, {
    ExternalAgentsProvider? externalAgents,
  }) {
    _captureProvider = capture;
    _conversationProvider = conversations;
    if (externalAgents != null) {
      attachExternalAgentsProvider(externalAgents);
    }
    if (!_initialized && isSupported) {
      _initialized = true;
      _listenEvents();
      _listenSelfhostAuthState();
      unawaited(syncAuthContext());
      unawaited(refreshStatus());
      _authRefreshTimer?.cancel();
      _authRefreshTimer = Timer.periodic(const Duration(minutes: 40), (_) {
        unawaited(syncAuthContext());
      });
    }
    _onExternalAgentsChanged();
    _enforceActiveDeviceExclusivity();
  }

  void _onExternalAgentsChanged() {
    if (!isSupported) return;
    final provider = _externalAgentsProvider;
    if (provider == null || !provider.hasLoaded) return;
    final signature = provider.agents
        .map((a) => '${a.id}:${a.name}:${a.isDefault}:${a.effectiveAvatarUrl ?? ''}:${a.effectiveVoiceId ?? ''}')
        .join('|');
    if (signature == _lastSyncedAgentsSignature) return;
    _lastSyncedAgentsSignature = signature;
    unawaited(syncCodecAgents());
  }

  Future<void> syncCodecAgents() async {
    if (!isSupported) return;
    try {
      await _methodChannel.invokeMethod<bool>('syncCodecAgents');
    } catch (e) {
      Logger.debug('[WearDeviceProvider] syncCodecAgents error: $e');
    }
  }

  void _listenSelfhostAuthState() {
    if (!_isSelfhostedAuth) return;
    _authStateSub?.cancel();
    _lastAuthUid = SelfhostAuthTokenGateway.instance.currentUser?.uid;
    _authStateSub = SelfhostAuthTokenGateway.instance.authStateChanges.listen((AuthUserSnapshot? user) {
      final nextUid = user?.uid;
      if (nextUid == null || nextUid.isEmpty) {
        _lastAuthUid = null;
        unawaited(_methodChannel.invokeMethod<bool>('clearAuthContext').catchError((Object _) => false));
      } else if (nextUid != _lastAuthUid) {
        _lastAuthUid = nextUid;
        unawaited(syncAuthContext(forceCompanionRefresh: true));
      }
    });
  }

  void _enforceActiveDeviceExclusivity() {
    final capture = _captureProvider;
    if (capture == null) return;
    if (_isRecording && capture.havingRecordingDevice && !capture.isPaused) {
      _pausedOmiForWear = true;
      unawaited(capture.pauseCapture().catchError((Object e) {
        Logger.debug('[WearDeviceProvider] pauseCapture exclusivity error: $e');
      }));
    }
  }

  void _listenEvents() {
    _eventSub?.cancel();
    _eventSub = _eventChannel.receiveBroadcastStream().listen(
      (dynamic raw) {
        if (raw is! Map) return;
        final type = raw['type'] as String?;
        if (type == 'state') {
          final nodeId = raw['nodeId'] as String? ?? '';
          final stateJson = raw['stateJson'] as String?;
          final inboxCount = (raw['pendingInboxCount'] as num?)?.toInt() ?? _pendingInboxCount;
          if (nodeId.isNotEmpty) {
            _isConnected = true;
            _nodeId = nodeId;
          }
          _pendingInboxCount = inboxCount;
          if (stateJson != null && stateJson.isNotEmpty) {
            applyWatchStateJson(stateJson);
          } else {
            notifyListeners();
          }
        } else if (type == 'incoming_ring') {
          final ringJson = raw['ringJson'] as String?;
          final ring = _parseIncomingRingJson(ringJson);
          if (ring != null && !_incomingRingController.isClosed) {
            _incomingRingController.add(ring);
          }
        } else if (type == 'config') {
          if (raw['uploadOnlyOnCharger'] is bool) {
            _uploadOnlyOnCharger = raw['uploadOnlyOnCharger'] as bool;
          }
          if (raw['vadEnabled'] is bool) {
            _vadEnabled = raw['vadEnabled'] as bool;
          }
          _configPendingSync = false;
          notifyListeners();
        } else if (type == 'chunkReceived') {
          _pendingInboxCount = (raw['pendingInboxCount'] as num?)?.toInt() ?? _pendingInboxCount;
          notifyListeners();
        } else if (type == 'chunkUploaded') {
          _pendingInboxCount = (raw['pendingInboxCount'] as num?)?.toInt() ?? 0;
          _lastSyncAtMs = DateTime.now().millisecondsSinceEpoch;
          notifyListeners();
          unawaited(_conversationProvider?.fetchConversations());
        } else if (type == 'authNeeded') {
          _pendingInboxCount = (raw['pendingInboxCount'] as num?)?.toInt() ?? _pendingInboxCount;
          unawaited(syncAuthContext(forceCompanionRefresh: true));
        }
      },
      onError: (Object err) {
        Logger.debug('[WearDeviceProvider] event stream error: $err');
      },
    );
  }

  Future<void> syncAuthContext({bool forceCompanionRefresh = false}) async {
    if (!isSupported) return;
    try {
      final baseUrl = (_baseUrlProvider?.call() ?? Env.apiBaseUrl ?? '').trim();
      final tokenProvider = _accessTokenProvider;
      final freshToken = tokenProvider != null
          ? await tokenProvider()
          : await AuthService.instance.getIdToken();
      final accessToken = (freshToken != null && freshToken.isNotEmpty)
          ? freshToken
          : (tokenProvider != null ? '' : SharedPreferencesUtil().authToken);
      if (baseUrl.isEmpty || accessToken.isEmpty) {
        await _methodChannel.invokeMethod<bool>('clearAuthContext');
        return;
      }

      if (_isSelfhostedAuth) {
        final hasCompanionRefresh =
            await _methodChannel.invokeMethod<bool>('hasCompanionRefreshToken') ?? false;
        if (forceCompanionRefresh || !hasCompanionRefresh) {
          try {
            final companionProvider = _companionSessionProvider;
            final companion = companionProvider != null
                ? await companionProvider(accessToken)
                : await SelfhostAuthTokenGateway.instance.createCompanionSession(accessToken: accessToken);
            if (companion != null) {
              await _methodChannel.invokeMethod<bool>('syncAuthContext', {
                'baseUrl': baseUrl,
                'accessToken': companion.accessToken,
                'refreshToken': companion.refreshToken,
              });
              return;
            }
          } catch (e) {
            Logger.debug('[WearDeviceProvider] createCompanionSession fallback: $e');
          }
        }
      }

      await _methodChannel.invokeMethod<bool>('syncAuthContext', {
        'baseUrl': baseUrl,
        'accessToken': accessToken,
      });
    } catch (e) {
      Logger.debug('[WearDeviceProvider] syncAuthContext error: $e');
    }
  }

  Future<void> refreshStatus() async {
    if (!isSupported) return;
    try {
      final raw = await _methodChannel.invokeMapMethod<String, dynamic>('getStatus');
      if (raw == null) return;
      _isConnected = raw['connected'] == true;
      _nodeId = raw['nodeId'] as String? ?? _nodeId;
      final nodeName = raw['nodeName'] as String? ?? '';
      if (nodeName.isNotEmpty && _watchName.isEmpty) {
        _watchName = nodeName;
      }
      _pendingInboxCount = (raw['pendingInboxCount'] as num?)?.toInt() ?? _pendingInboxCount;
      if (raw['backgroundCallsEnabled'] is bool) {
        _backgroundCallsEnabled = raw['backgroundCallsEnabled'] as bool;
      }
      final stateJson = raw['stateJson'] as String?;
      if (stateJson != null && stateJson.isNotEmpty) {
        applyWatchStateJson(stateJson, notify: false);
      }
      if (_isConnected &&
          _activeDevice == ActiveRecordingDevice.omi &&
          _captureProvider != null &&
          !_captureProvider!.havingRecordingDevice) {
        _activeDevice = ActiveRecordingDevice.wear;
      }
      notifyListeners();
    } catch (e) {
      Logger.debug('[WearDeviceProvider] refreshStatus error: $e');
    }
  }

  @visibleForTesting
  void setConnectedForTesting(bool connected) {
    _isConnected = connected;
  }

  @visibleForTesting
  void applyWatchStateJson(String stateJson, {bool notify = true}) {
    try {
      final map = jsonDecode(stateJson) as Map<String, dynamic>;
      final wasRecording = _isRecording;
      _isRecording = map['isRecording'] == true;
      _startedAtMs = (map['startedAtMs'] as num?)?.toInt() ?? 0;
      _voiceDetected = map['voiceDetected'] == true;
      _pieceActive = map['pieceActive'] == true;
      _vadEnabled = map['vadEnabled'] as bool? ?? _vadEnabled;
      _uploadOnlyOnCharger = map['uploadOnlyOnCharger'] as bool? ?? _uploadOnlyOnCharger;
      _configPendingSync = false;
      _batteryPercent = (map['batteryPercent'] as num?)?.toInt() ?? _batteryPercent;
      _isCharging = map['isCharging'] == true;
      _queuedChunks = (map['queuedChunks'] as num?)?.toInt() ?? _queuedChunks;
      _queuedBytes = (map['queuedBytes'] as num?)?.toInt() ?? _queuedBytes;
      _isSyncing = map['isSyncing'] == true;
      _lastSyncAtMs = (map['lastSyncAtMs'] as num?)?.toInt() ?? _lastSyncAtMs;
      final rawErr = (map['lastError'] as String?)?.trim() ?? '';
      _lastError = rawErr.isEmpty ? null : rawErr;
      final deviceName = map['deviceName'] as String?;
      if (deviceName != null && deviceName.isNotEmpty) {
        _watchName = deviceName;
      }

      if (_isRecording) {
        _startConfirmTimer?.cancel();
        _isStartingWatch = false;
        if (!wasRecording) {
          _activateWatchAndPauseOmi();
        }
      } else {
        if (_isStartingWatch && _lastError != null) {
          _startConfirmTimer?.cancel();
          _isStartingWatch = false;
        }
        if (wasRecording) {
          _fallbackToOmiAfterWatchStop();
        }
      }
      if (notify) notifyListeners();
    } catch (e) {
      Logger.debug('[WearDeviceProvider] invalid watch state json: $e');
    }
  }

  void _activateWatchAndPauseOmi() {
    _activeDevice = ActiveRecordingDevice.wear;
    final capture = _captureProvider;
    if (capture != null && !capture.isPaused && capture.havingRecordingDevice) {
      _pausedOmiForWear = true;
      unawaited(capture.pauseCapture().catchError((Object e) {
        Logger.debug('[WearDeviceProvider] pauseCapture for wear error: $e');
      }));
    }
  }

  @visibleForTesting
  void handleWatchStopped({bool? omiConnectedOverride}) {
    _fallbackToOmiAfterWatchStop(omiConnectedOverride: omiConnectedOverride);
  }

  void _fallbackToOmiAfterWatchStop({bool? omiConnectedOverride}) {
    if (_activeDevice != ActiveRecordingDevice.wear) return;
    final capture = _captureProvider;
    final omiConnected = omiConnectedOverride ?? (capture?.havingRecordingDevice ?? false);
    if (!omiConnected) return;
    _activeDevice = ActiveRecordingDevice.omi;
    if (capture != null && _pausedOmiForWear && capture.isPaused) {
      _pausedOmiForWear = false;
      unawaited(capture.resumeCapture().catchError((Object e) {
        Logger.debug('[WearDeviceProvider] resumeCapture after watch stop error: $e');
      }));
    }
  }

  Future<void> selectActiveDevice(ActiveRecordingDevice target) async {
    if (_activeDevice == target) return;
    final previous = _activeDevice;
    _activeDevice = target;
    notifyListeners();

    if (target == ActiveRecordingDevice.wear) {
      // Only pause Omi once the watch is confirmed recording; never leave both idle.
      if (_isRecording) {
        _activateWatchAndPauseOmi();
      }
    } else if (target == ActiveRecordingDevice.omi) {
      if (_isRecording) {
        await stopWatchRecording();
      }
      final capture = _captureProvider;
      if (previous == ActiveRecordingDevice.wear && _pausedOmiForWear && capture != null && capture.isPaused) {
        _pausedOmiForWear = false;
        try {
          await capture.resumeCapture();
        } catch (e) {
          Logger.debug('[WearDeviceProvider] resumeCapture failed: $e');
        }
      }
    } else if (target == ActiveRecordingDevice.phone) {
      if (_isRecording) {
        await stopWatchRecording();
      }
    }
  }

  Future<bool> toggleWatchRecording() async {
    if (_isRecording) {
      return stopWatchRecording();
    }
    return startWatchRecording();
  }

  Future<bool> startWatchRecording() async {
    if (!isSupported) return false;
    await syncAuthContext();
    _startConfirmTimer?.cancel();
    _isStartingWatch = true;
    _lastError = null;
    notifyListeners();
    try {
      final ok = await _methodChannel.invokeMethod<bool>('startWatchRecording') ?? false;
      if (!ok) {
        _isStartingWatch = false;
        _lastError = 'Watch not reachable over Bluetooth — open reMIND on your watch';
        notifyListeners();
        return false;
      }
      // Wait for the watch to confirm real mic capture via /remind/state instead of
      // assuming success (Wear OS 5/6 blocks background microphone FGS starts).
      _startConfirmTimer = Timer(_startTimeout, () {
        if (!_isRecording && _isStartingWatch) {
          _isStartingWatch = false;
          _lastError ??= 'Tap the notification or Start on your watch to open the mic';
          notifyListeners();
        }
      });
      return true;
    } catch (e) {
      _isStartingWatch = false;
      _lastError = 'Unable to reach watch: $e';
      notifyListeners();
      Logger.debug('[WearDeviceProvider] startWatchRecording error: $e');
      return false;
    }
  }

  Future<bool> stopWatchRecording() async {
    if (!isSupported) return false;
    _startConfirmTimer?.cancel();
    _isStartingWatch = false;
    try {
      final ok = await _methodChannel.invokeMethod<bool>('stopWatchRecording') ?? false;
      if (ok) {
        _isRecording = false;
        _startedAtMs = 0;
        _fallbackToOmiAfterWatchStop();
        notifyListeners();
      }
      return ok;
    } catch (e) {
      Logger.debug('[WearDeviceProvider] stopWatchRecording error: $e');
      return false;
    }
  }

  Future<void> setUploadOnlyOnCharger(bool enabled) async {
    _uploadOnlyOnCharger = enabled;
    _configPendingSync = true;
    notifyListeners();
    if (!isSupported) return;
    try {
      final delivered = await _methodChannel.invokeMethod<bool>('setWatchConfig', {
            'uploadOnlyOnCharger': enabled,
            'vadEnabled': _vadEnabled,
          }) ??
          false;
      if (delivered) {
        _configPendingSync = false;
        notifyListeners();
      }
    } catch (e) {
      Logger.debug('[WearDeviceProvider] setUploadOnlyOnCharger error: $e');
    }
  }

  Future<void> setVadEnabled(bool enabled) async {
    _vadEnabled = enabled;
    _configPendingSync = true;
    notifyListeners();
    if (!isSupported) return;
    try {
      final delivered = await _methodChannel.invokeMethod<bool>('setWatchConfig', {
            'uploadOnlyOnCharger': _uploadOnlyOnCharger,
            'vadEnabled': enabled,
          }) ??
          false;
      if (delivered) {
        _configPendingSync = false;
        notifyListeners();
      }
    } catch (e) {
      Logger.debug('[WearDeviceProvider] setVadEnabled error: $e');
    }
  }

  Future<void> setBackgroundCallsEnabled(bool enabled) async {
    _backgroundCallsEnabled = enabled;
    notifyListeners();
    if (!isSupported) return;
    try {
      final persisted = await _methodChannel.invokeMethod<bool>(
            'setBackgroundCallsEnabled',
            {'enabled': enabled},
          ) ??
          enabled;
      if (persisted != _backgroundCallsEnabled) {
        _backgroundCallsEnabled = persisted;
        notifyListeners();
      }
    } catch (e) {
      Logger.debug('[WearDeviceProvider] setBackgroundCallsEnabled error: $e');
    }
  }

  Future<void> syncWatchNow() async {
    if (!isSupported) return;
    await syncAuthContext();
    try {
      await _methodChannel.invokeMethod<bool>('syncWatchNow');
    } catch (e) {
      Logger.debug('[WearDeviceProvider] syncWatchNow error: $e');
    }
  }

  ExternalAgentRing? _parseIncomingRingJson(String? raw) {
    if (raw == null || raw.trim().isEmpty) return null;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is! Map) return null;
      final ring = ExternalAgentRing.fromJson(Map<String, dynamic>.from(decoded));
      if (ring.id.isEmpty || ring.agentId.isEmpty) return null;
      return ring;
    } catch (e) {
      Logger.debug('[WearDeviceProvider] failed parsing incoming ring JSON: $e');
      return null;
    }
  }

  Future<ExternalAgentRing?> consumePendingIncomingRing() async {
    if (!isSupported) return null;
    try {
      final raw = await _methodChannel.invokeMethod<String>('consumePendingIncomingRing');
      return _parseIncomingRingJson(raw);
    } catch (e) {
      Logger.debug('[WearDeviceProvider] consumePendingIncomingRing error: $e');
      return null;
    }
  }

  Future<void> endLockscreenCall() async {
    if (!isSupported) return;
    try {
      await _methodChannel.invokeMethod<bool>('endLockscreenCall');
    } catch (e) {
      Logger.debug('[WearDeviceProvider] endLockscreenCall error: $e');
    }
  }

  @override
  void dispose() {
    _externalAgentsProvider?.removeListener(_onExternalAgentsChanged);
    _startConfirmTimer?.cancel();
    _authRefreshTimer?.cancel();
    _eventSub?.cancel();
    _authStateSub?.cancel();
    unawaited(_incomingRingController.close());
    super.dispose();
  }
}
