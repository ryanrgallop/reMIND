import 'dart:async';

import 'package:flutter/foundation.dart';

import 'package:omi/backend/http/api/users.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/env/env.dart';
import 'package:omi/env/environment_profile.dart';
import 'package:omi/flavors.dart';
import 'package:omi/services/auth/auth_token_result.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/onboarding_sync_runtime.dart';
import 'package:omi/services/pending_work/pending_work_store.dart';
import 'package:omi/services/siri_integration.dart';
import 'package:omi/utils/jwt_expiry.dart';
import 'package:omi/utils/logger.dart';
import 'package:omi/utils/platform/platform_manager.dart';

final class AnonymousSourceMigration {
  const AnonymousSourceMigration({required this.uid, required this.token});

  final String uid;
  final String token;
}

final class ProviderLinkResult {
  const ProviderLinkResult({required this.destinationUid, this.destinationSession, this.anonymousSourceMigration});

  final String? destinationUid;
  final AuthSessionSnapshot? destinationSession;
  final AnonymousSourceMigration? anonymousSourceMigration;
}

@visibleForTesting
Future<ProviderLinkResult> resolveProviderCredentialCollision({
  required String sourceUid,
  required bool sourceIsAnonymous,
  required Future<String?> Function() captureSourceToken,
  required Future<String?> Function() establishDestination,
}) async {
  final sourceToken = sourceIsAnonymous ? await captureSourceToken() : null;
  final anonymousSourceMigration =
      sourceToken == null ? null : AnonymousSourceMigration(uid: sourceUid, token: sourceToken);
  final destinationUid = await establishDestination();
  return ProviderLinkResult(destinationUid: destinationUid, anonymousSourceMigration: anonymousSourceMigration);
}

class AuthService {
  static final AuthService _instance = AuthService._internal();
  static AuthService get instance => _instance;

  AuthService._internal()
      : _tokenGateway = SelfhostAuthTokenGateway.instance,
        _selfhostClient = SelfhostAuthClient(),
        _refreshAttemptTimeout = _selfhostRefreshAttemptTimeout,
        _refreshDelay = _defaultRefreshDelay,
        _recordTelemetry = _recordProductionTelemetry,
        _telemetryContextProvider = _productionTelemetryContext,
        _prepareSiriSignOut = SiriIntegration.current.prepareForSignOut,
        _siriPreparationTimeout = const Duration(seconds: 2),
        _reuseFreshCachedSelfhostToken = null;

  @visibleForTesting
  AuthService.forTesting({
    required AuthTokenGateway tokenGateway,
    AuthRefreshDelay? refreshDelay,
    Duration? refreshAttemptTimeout,
    AuthTelemetryRecorder? recordTelemetry,
    AuthTelemetryContextProvider? telemetryContextProvider,
    Future<void> Function()? prepareSiriSignOut,
    Duration siriPreparationTimeout = const Duration(seconds: 2),
    bool? reuseFreshCachedSelfhostToken,
  })  : _tokenGateway = tokenGateway,
        _refreshAttemptTimeout = refreshAttemptTimeout ?? _defaultRefreshAttemptTimeout,
        _refreshDelay = refreshDelay ?? _defaultRefreshDelay,
        _recordTelemetry = recordTelemetry ?? ((eventName, properties) {}),
        _telemetryContextProvider = telemetryContextProvider ?? (() => const {}),
        _prepareSiriSignOut = prepareSiriSignOut ?? (() async {}),
        _siriPreparationTimeout = siriPreparationTimeout,
        _reuseFreshCachedSelfhostToken = reuseFreshCachedSelfhostToken,
        _selfhostClient = SelfhostAuthClient();

  static void installLocalHarnessTokenGateway(AuthTokenGateway gateway) {
    assert(kDebugMode, 'local-harness token gateway is a debug-only seam');
    assert(Env.profile == AppEnvironmentProfile.localDev, 'local-harness token gateway requires the local_dev profile');
    _instance._tokenGateway = gateway;
  }

  static const int _maxRefreshAttempts = 3;
  static const Duration _defaultRefreshAttemptTimeout = Duration(seconds: 8);
  static const Duration _selfhostRefreshAttemptTimeout = Duration(seconds: 15);
  static const Duration _selfhostCachedTokenBuffer = Duration(minutes: 5);
  static const List<Duration> _refreshRetryDelays = [Duration(milliseconds: 200), Duration(milliseconds: 500)];

  static Future<void> _defaultRefreshDelay(Duration duration) => Future<void>.delayed(duration);

  AuthTokenGateway _tokenGateway;
  final SelfhostAuthClient _selfhostClient;
  final Duration _refreshAttemptTimeout;
  final AuthRefreshDelay _refreshDelay;
  final AuthTelemetryRecorder _recordTelemetry;
  final AuthTelemetryContextProvider _telemetryContextProvider;
  final Future<void> Function() _prepareSiriSignOut;
  final Duration _siriPreparationTimeout;
  final bool? _reuseFreshCachedSelfhostToken;

  Future<void> _prepareSiriBestEffort() async {
    try {
      await _prepareSiriSignOut().timeout(_siriPreparationTimeout);
    } catch (error) {
      Logger.debug('Siri sign-out preparation deferred: ${error.runtimeType}');
    }
  }

  final StreamController<AuthSessionExpiredEvent> _sessionExpiredController =
      StreamController<AuthSessionExpiredEvent>.broadcast(sync: true);
  final StreamController<int> _sessionGenerationController = StreamController<int>.broadcast(sync: true);
  Future<AuthTokenResult>? _refreshInFlight;
  Future<void>? _expireSessionInFlight;
  Object? _expirationOwner;
  bool _sessionExpired = false;
  int _sessionGeneration = 0;
  String? _refreshUserUid;

  Stream<AuthSessionExpiredEvent> get sessionExpiredEvents => _sessionExpiredController.stream;

  Stream<int> get sessionGenerationEvents => _sessionGenerationController.stream;

  AuthSessionSnapshot? captureSessionSnapshot({String? expectedUid}) {
    handleAuthUserChanged(_tokenGateway.currentUser?.uid);
    final user = _tokenGateway.currentUser;
    if (_sessionExpired || user == null || user.isAnonymous) return null;
    if (expectedUid != null && user.uid != expectedUid) return null;
    return AuthSessionSnapshot(ownerUid: user.uid, generation: _sessionGeneration);
  }

  bool isSessionSnapshotCurrent(AuthSessionSnapshot snapshot) {
    final user = _tokenGateway.currentUser;
    return !_sessionExpired &&
        user != null &&
        !user.isAnonymous &&
        user.uid == snapshot.ownerUid &&
        _sessionGeneration == snapshot.generation;
  }

  static void _recordProductionTelemetry(String eventName, Map<String, dynamic> properties) {
    PlatformManager.instance.analytics.track(eventName, properties: properties);
  }

  static Map<String, dynamic> _productionTelemetryContext() => {
        'platform': PlatformManager.instance.platform,
        'app_version': PlatformManager.instance.appVersion,
        'release_channel': Env.isTestFlight ? 'testflight' : (F.env == Environment.prod ? 'app_store' : 'dev'),
      };

  bool isSignedIn() {
    final user = _tokenGateway.currentUser;
    return user != null && !user.isAnonymous;
  }

  bool get isSelfhostAuth => true;

  AuthUserSnapshot? get currentUser => _tokenGateway.currentUser;

  String? get currentUid => _tokenGateway.currentUser?.uid;

  Stream<AuthUserSnapshot?> get authStateChanges {
    final gateway = _tokenGateway;
    if (gateway is SelfhostAuthTokenGateway) {
      return gateway.authStateChanges;
    }
    return Stream<AuthUserSnapshot?>.value(gateway.currentUser);
  }

  Future<void> restoreSelfhostSession() async {
    await SelfhostAuthTokenGateway.instance.restorePersistedSession();
    final uid = SelfhostAuthTokenGateway.instance.currentUser?.uid;
    if (uid != null && uid.isNotEmpty) {
      markAuthenticatedUser(uid);
    }
  }

  Future<SelfhostAuthMode> fetchSelfhostAuthMode() => _selfhostClient.fetchMode();

  Future<SelfhostServerProbe> probeSelfhostServer(String serverUrl) => _selfhostClient.probeServer(serverUrl);

  Future<SelfhostAuthSession> changeSelfhostPassword({
    required String currentPassword,
    required String newPassword,
  }) async {
    final token = await getIdToken();
    if (token == null || token.isEmpty) {
      throw const SelfhostAuthException(401, 'Session expired. Sign in again to change your password.');
    }
    final session = await _selfhostClient.changePassword(
      accessToken: token,
      currentPassword: currentPassword,
      newPassword: newPassword,
    );
    await SelfhostAuthTokenGateway.instance.establishSession(session);
    markAuthenticatedUser(session.uid);
    return session;
  }

  Future<SelfhostAuthSession> signInWithSelfhostEmailPassword({
    required String email,
    required String password,
  }) async {
    return runAccountMutation(() async {
      final session = await _selfhostClient.login(email: email, password: password);
      await SelfhostAuthTokenGateway.instance.establishSession(session);
      markAuthenticatedUser(session.uid);
      return session;
    });
  }

  Future<SelfhostAuthSession> registerWithSelfhostEmailPassword({
    required String email,
    required String password,
    String? displayName,
  }) async {
    return runAccountMutation(() async {
      final session = await _selfhostClient.register(
        email: email,
        password: password,
        displayName: displayName,
      );
      await SelfhostAuthTokenGateway.instance.establishSession(session);
      markAuthenticatedUser(session.uid);
      return session;
    });
  }

  Future<void> _accountMutationTail = Future<void>.value();

  Future<T> runAccountMutation<T>(Future<T> Function() mutation) {
    final pending = _accountMutationTail.then((_) => mutation());
    _accountMutationTail = pending.then<void>((_) {}, onError: (Object _, StackTrace __) {});
    return pending;
  }

  Future<void> signOut() => runAccountMutation(() async {
        await _prepareSiriBestEffort();
        _invalidateRefreshes();
        _clearCachedIdentityAndAuth();
        await _tokenGateway.signOut();
      });

  Future<void> signOutForAccountSwitch() => runAccountMutation(() async {
        await _prepareSiriBestEffort();
        handleAuthUserChanged(null);
        await _tokenGateway.signOut();
      });

  void _invalidateRefreshes() {
    PendingWorkStore.instance.reset();
    _sessionGeneration++;
    _refreshInFlight = null;
    _sessionGenerationController.add(_sessionGeneration);
  }

  void handleAuthUserChanged(String? uid) {
    if (_refreshUserUid == uid) return;
    _refreshUserUid = uid;
    _invalidateRefreshes();
  }

  void markAuthenticatedUser(String uid) {
    _refreshUserUid = uid;
    _sessionExpired = false;
    _invalidateRefreshes();
  }

  void _clearCachedAuth() {
    SharedPreferencesUtil().authToken = '';
    SharedPreferencesUtil().tokenExpirationTime = 0;
  }

  void _clearCachedIdentityAndAuth() {
    SharedPreferencesUtil().clearUserDisplayCache();
  }

  Future<String?> getIdToken() async {
    final reuseCached = _reuseFreshCachedSelfhostToken ?? true;
    if (reuseCached && !_sessionExpired && _tokenGateway.currentUser != null) {
      final storedToken = SharedPreferencesUtil().authToken;
      if (storedToken.isNotEmpty) {
        final expiry = jwtExpiry(storedToken);
        if (expiry != null && expiry.isAfter(DateTime.now().add(_selfhostCachedTokenBuffer))) {
          return storedToken;
        }
      }
    }
    final result = await refreshIdToken();
    switch (result) {
      case AuthTokenSuccess(:final token):
        return token;
      case AuthTokenMissingToken():
        await expireSession(const AuthSessionExpiredEvent(reason: AuthSessionExpirationReason.missingToken));
        break;
      case AuthTokenTerminalFailure(:final code):
        await expireSession(
          AuthSessionExpiredEvent(reason: AuthSessionExpirationReason.terminalTokenFailure, code: code),
        );
        break;
      case AuthTokenMissingUser():
      case AuthTokenTransientFailure():
        break;
    }
    return null;
  }

  Future<AuthTokenResult> refreshIdToken() {
    if (_sessionExpired) {
      return Future<AuthTokenResult>.value(const AuthTokenMissingUser());
    }
    final currentUid = _tokenGateway.currentUser?.uid;
    if (_refreshUserUid != currentUid) {
      _refreshUserUid = currentUid;
      _invalidateRefreshes();
    }
    final inFlight = _refreshInFlight;
    if (inFlight != null) return inFlight;

    final generation = _sessionGeneration;
    final refresh = _refreshIdTokenWithRetries(generation, currentUid);
    _refreshInFlight = refresh;
    unawaited(
      refresh.then<void>(
        (result) {
          if (identical(_refreshInFlight, refresh)) _refreshInFlight = null;
        },
        onError: (Object error, StackTrace stackTrace) {
          if (identical(_refreshInFlight, refresh)) _refreshInFlight = null;
        },
      ),
    );
    return refresh;
  }

  Future<AuthTokenResult> _refreshIdTokenWithRetries(int generation, String? expectedUid) async {
    if (generation != _sessionGeneration) return const AuthTokenMissingUser();
    if (expectedUid == null || _tokenGateway.currentUser?.uid != expectedUid) {
      Logger.debug('refreshIdToken: currentUser is null');
      _clearCachedAuth();
      return const AuthTokenMissingUser();
    }

    AuthTokenResult? lastRetryableFailure;
    for (var attempt = 0; attempt < _maxRefreshAttempts; attempt++) {
      if (generation != _sessionGeneration) return const AuthTokenMissingUser();
      final result = await _refreshIdTokenOnce(generation, expectedUid);
      if (result is! AuthTokenTransientFailure && result is! AuthTokenMissingToken) {
        if (result is AuthTokenTerminalFailure) {
          _recordRefreshFailure(failureClass: 'terminal', code: result.code);
        }
        return result;
      }
      lastRetryableFailure = result;
      if (attempt < _refreshRetryDelays.length) {
        await _refreshDelay(_refreshRetryDelays[attempt]);
      }
    }
    if (lastRetryableFailure is AuthTokenTransientFailure) {
      _recordRefreshFailure(failureClass: lastRetryableFailure.failureClass, code: lastRetryableFailure.code);
    } else if (lastRetryableFailure is AuthTokenMissingToken) {
      _recordRefreshFailure(failureClass: 'missing_token');
    }
    return lastRetryableFailure!;
  }

  Future<AuthTokenResult> _refreshIdTokenOnce(int generation, String expectedUid) async {
    try {
      final refreshed = await _tokenGateway.forceRefresh().timeout(_refreshAttemptTimeout);
      if (generation != _sessionGeneration || _tokenGateway.currentUser?.uid != expectedUid) {
        return const AuthTokenMissingUser();
      }
      final token = refreshed?.token;
      if (token == null || token.isEmpty) {
        Logger.debug('refreshIdToken: token refresh returned no token');
        return const AuthTokenMissingToken();
      }

      final user = _tokenGateway.currentUser;
      if (user == null || user.uid != expectedUid) {
        _clearCachedAuth();
        return const AuthTokenMissingUser();
      }

      SharedPreferencesUtil().uid = user.uid;
      SharedPreferencesUtil().tokenExpirationTime = refreshed?.expirationTime?.millisecondsSinceEpoch ?? 0;
      SharedPreferencesUtil().authToken = token;
      if (SharedPreferencesUtil().email.isEmpty) {
        SharedPreferencesUtil().email = user.email ?? '';
      }
      if (SharedPreferencesUtil().givenName.isEmpty) {
        final nameParts = user.displayName?.split(' ') ?? const <String>[];
        SharedPreferencesUtil().givenName = nameParts.isEmpty ? '' : nameParts.first;
        SharedPreferencesUtil().familyName = nameParts.length > 1 ? nameParts[1] : '';
      }
      _sessionExpired = false;
      return AuthTokenSuccess(token: token, expirationTime: refreshed?.expirationTime);
    } on TimeoutException {
      if (generation != _sessionGeneration) return const AuthTokenMissingUser();
      Logger.debug('refreshIdToken: forceRefresh timed out after $_refreshAttemptTimeout');
      return const AuthTokenTransientFailure(failureClass: 'refresh_timeout');
    } on SelfhostAuthTerminalException catch (e) {
      if (generation != _sessionGeneration) return const AuthTokenMissingUser();
      Logger.debug('refreshIdToken: SelfhostAuthTerminalException: ${e.code}');
      _clearCachedAuth();
      return AuthTokenTerminalFailure(code: e.code);
    } catch (e) {
      if (generation != _sessionGeneration) return const AuthTokenMissingUser();
      Logger.debug('refreshIdToken: token refresh failed transiently: ${e.runtimeType}');
      return const AuthTokenTransientFailure(failureClass: 'transient');
    }
  }

  void _recordRefreshFailure({required String failureClass, String? code}) {
    _recordTelemetry('auth_token_refresh_failed', {
      'failure_class': failureClass,
      'code': code ?? failureClass,
      ..._telemetryContextProvider(),
    });
  }

  void recordAuthenticatedRequest401({required bool recovered, required String outcome}) {
    _recordTelemetry('authenticated_request_401', {
      'recovered': recovered,
      'outcome': outcome,
      ..._telemetryContextProvider(),
    });
  }

  Future<void> expireSession(AuthSessionExpiredEvent event) {
    final inFlight = _expireSessionInFlight;
    if (_sessionExpired) return inFlight ?? Future<void>.value();

    final ownerUid = _tokenGateway.currentUser?.uid;
    final owner = Object();
    _expirationOwner = owner;
    _sessionExpired = true;
    _invalidateRefreshes();
    final generation = _sessionGeneration;
    _clearCachedIdentityAndAuth();
    _sessionExpiredController.add(event);
    final expiration = _runSessionExpiration(ownerUid, generation, owner);
    _expireSessionInFlight = expiration;
    return expiration;
  }

  Future<void> _runSessionExpiration(String? ownerUid, int generation, Object owner) async {
    await _prepareSiriBestEffort();
    try {
      await runAccountMutation(() async {
        if (_sessionGeneration != generation ||
            _tokenGateway.currentUser?.uid != ownerUid ||
            !identical(_expirationOwner, owner)) return;
        await _tokenGateway.signOut();
      });
    } catch (e) {
      Logger.debug('expireSession: sign-out failed: ${e.runtimeType}');
    } finally {
      if (identical(_expirationOwner, owner)) {
        _expireSessionInFlight = null;
        _expirationOwner = null;
      }
    }
  }

  Future<void> restoreOnboardingState() async => _restoreOnboardingState();

  Future<void> _restoreOnboardingState() async {
    try {
      OnboardingSyncRuntime.wake();
      final session = captureSessionSnapshot();
      if (session == null) return;
      final pendingSourceAtStart = OnboardingSyncRuntime.hasPendingAcquisitionSource;
      final localSourceAtStart = SharedPreferencesUtil().foundOmiSource;
      final state = await getUserOnboardingState();
      if (state != null && isSessionSnapshotCurrent(session)) {
        if (state['completed'] == true) {
          SharedPreferencesUtil().onboardingCompleted = true;
        }
        final acquisitionSource = state['acquisition_source'] as String? ?? '';
        if (acquisitionSource.isNotEmpty &&
            !pendingSourceAtStart &&
            !OnboardingSyncRuntime.hasPendingAcquisitionSource &&
            SharedPreferencesUtil().foundOmiSource == localSourceAtStart) {
          SharedPreferencesUtil().foundOmiSource = acquisitionSource;
        }
        final serverLanguage = await getUserPrimaryLanguage();
        if (serverLanguage != null && serverLanguage.isNotEmpty && isSessionSnapshotCurrent(session)) {
          SharedPreferencesUtil().userPrimaryLanguage = serverLanguage;
          SharedPreferencesUtil().hasSetPrimaryLanguage = true;
        }
      }
    } catch (e) {
      Logger.debug('restoreOnboardingState failed: $e');
    }
  }

  Future<void> updateGivenName(String fullName) async {
    try {
      SharedPreferencesUtil().givenName = fullName.split(' ')[0];
      if (fullName.split(' ').length > 1) {
        SharedPreferencesUtil().familyName = fullName.split(' ').sublist(1).join(' ');
      }
      SelfhostAuthTokenGateway.instance.updateDisplayName(fullName);
    } catch (e) {
      Logger.debug('Error in updateGivenName: $e');
    }
  }

  Future<ProviderLinkResult?> linkWithGoogle() async => null;

  Future<ProviderLinkResult?> linkWithApple() async => null;
}
