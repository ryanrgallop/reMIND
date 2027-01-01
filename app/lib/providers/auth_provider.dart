import 'dart:async';

import 'package:flutter_timezone/flutter_timezone.dart';
import 'package:url_launcher/url_launcher.dart';

import 'package:omi/app_globals.dart';
import 'package:omi/backend/http/api/account_deletion.dart';
import 'package:omi/backend/http/api/apps.dart' as apps_api;
import 'package:omi/backend/http/api/notifications.dart';
import 'package:omi/backend/http/api_result.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/providers/base_provider.dart';
import 'package:omi/services/account_cutover/account_cutover_runtime.dart';
import 'package:omi/services/account_deletion_data.dart';
import 'package:omi/services/auth/auth_token_result.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/services/connectivity_service.dart';
import 'package:omi/services/notifications.dart';
import 'package:omi/utils/alerts/app_snackbar.dart';
import 'package:omi/utils/auth/clear_user_state.dart';
import 'package:omi/utils/logger.dart';

Future<ProviderLinkResult?> completeProviderLinkAndMigrate({
  required Future<ProviderLinkResult?> Function() linkProvider,
  required Future<bool> Function(String sourceUid, String sourceToken, AuthSessionSnapshot destination) migrate,
}) async {
  final result = await linkProvider();
  final source = result?.anonymousSourceMigration;
  final destinationUid = result?.destinationUid;
  if (source != null && destinationUid != null && destinationUid != source.uid) {
    final destination = result!.destinationSession;
    if (destination == null || destination.ownerUid != destinationUid) {
      throw StateError('Migration destination session is missing');
    }
    await migrate(source.uid, source.token, destination);
  }
  return result;
}

class AuthenticationProvider extends BaseProvider {
  AuthUserSnapshot? user;
  String? authToken;
  bool _loading = false;
  bool _requiresReauthentication = false;
  AuthSessionExpirationReason? _sessionExpirationReason;
  int _sessionExpirationGeneration = 0;
  StreamSubscription<AuthUserSnapshot?>? _selfhostAuthStateSubscription;
  StreamSubscription<AuthSessionExpiredEvent>? _sessionExpiredSubscription;

  @override
  bool get loading => _loading;
  bool get requiresReauthentication => _requiresReauthentication;
  bool get isSelfhostAuth => true;
  String? get currentUid => AuthService.instance.currentUid;
  AuthSessionExpirationReason? get sessionExpirationReason => _sessionExpirationReason;
  int get sessionExpirationGeneration => _sessionExpirationGeneration;

  AuthenticationProvider({bool initializeListeners = true}) {
    if (initializeListeners) _initializeAuthListeners();
  }

  static const _pendingDeletionUidsKey = 'pendingDeletionOwnerUids';
  String _startupUid = '';
  String? _deletionStatusUid;
  Future<ApiResult<AccountDeletionStatus>>? _deletionStatus;

  Future<ApiResult<AccountDeletionStatus>> checkAccountDeletion({bool refresh = false}) {
    final uid = currentUid;
    if (refresh || uid != _deletionStatusUid || _deletionStatus == null) {
      _deletionStatusUid = uid;
      _deletionStatus = _readDeletionStatusForOwner(uid);
    }
    return _deletionStatus!;
  }

  Future<ApiResult<AccountDeletionStatus>> _readDeletionStatusForOwner(String? uid) async {
    if (uid == null || uid.isEmpty) return const ApiFailure(ApiProblem(ApiProblemKind.authTerminal));
    final prefs = SharedPreferencesUtil();
    final result = await readAccountDeletionForSignIn(
      allowCachedOfflineAccount: canUseCachedAccountOffline(
        uid: uid,
        startupUid: _startupUid,
        pendingUid: prefs.getStringList(_pendingDeletionUidsKey).contains(uid) ? uid : '',
        onboardingCompleted: prefs.onboardingCompleted,
      ),
    );
    if (currentUid != uid) return const ApiFailure(ApiProblem(ApiProblemKind.authTerminal));
    if (result case ApiSuccess<AccountDeletionStatus>(:final data)) {
      final pending = prefs.getStringList(_pendingDeletionUidsKey).toSet();
      final changed = data.pendingDeletion ? pending.add(uid) : pending.remove(uid);
      if (changed) await prefs.saveStringList(_pendingDeletionUidsKey, pending.toList());
    }
    return result;
  }

  void _initializeAuthListeners() {
    _startupUid = SharedPreferencesUtil().uid;
    Future.microtask(() {
      _selfhostAuthStateSubscription = AuthService.instance.authStateChanges
          .distinct((p, n) => p?.uid == n?.uid)
          .listen((AuthUserSnapshot? snapshot) async {
        AuthService.instance.handleAuthUserChanged(snapshot?.uid);
        user = snapshot;
        if (snapshot == null) {
          _deletionStatus = null;
          _deletionStatusUid = null;
          authToken = null;
        } else {
          authToken = SharedPreferencesUtil().authToken;
          if (authToken != null && authToken!.isNotEmpty) {
            _requiresReauthentication = false;
          }
        }
        unawaited(AccountCutoverRuntime.instance.bindAuthenticatedOwner(snapshot?.uid));
        notifyListeners();
      });
      _sessionExpiredSubscription = AuthService.instance.sessionExpiredEvents.listen((event) async {
        _requiresReauthentication = true;
        _sessionExpirationReason = event.reason;
        _sessionExpirationGeneration++;
        user = null;
        authToken = null;
        final rootContext = globalNavigatorKey.currentContext;
        if (rootContext != null && rootContext.mounted) {
          clearAllUserState(rootContext);
        }
        notifyListeners();
      });
    });
  }

  bool isSignedIn() => !_requiresReauthentication && AuthService.instance.isSignedIn();

  @override
  void dispose() {
    _selfhostAuthStateSubscription?.cancel();
    _sessionExpiredSubscription?.cancel();
    super.dispose();
  }

  void setLoading(bool value) {
    _loading = value;
    notifyListeners();
  }

  bool get isLocalDevProfile => false;

  Future<SelfhostAuthMode> fetchSelfhostAuthMode() => AuthService.instance.fetchSelfhostAuthMode();

  Future<SelfhostServerProbe> probeSelfhostServer(String serverUrl) =>
      AuthService.instance.probeSelfhostServer(serverUrl);

  String applySelfhostServerUrl(String serverUrl) {
    final normalized = BackendUrlOverride.parse(serverUrl).url;
    SharedPreferencesUtil().customBackendUrl = normalized;
    BackendUrlOverride.restore(normalized);
    ConnectivityService().refreshForBackendChange();
    notifyListeners();
    return normalized;
  }

  Future<String?> changeSelfhostPassword({
    required String currentPassword,
    required String newPassword,
  }) async {
    try {
      final session = await AuthService.instance.changeSelfhostPassword(
        currentPassword: currentPassword,
        newPassword: newPassword,
      );
      authToken = session.accessToken;
      notifyListeners();
      return null;
    } catch (e) {
      Logger.debug('Selfhost change password error: $e');
      return e.toString();
    }
  }

  Future<String?> onSelfhostSignIn({
    required String email,
    required String password,
    required Function() onSignIn,
  }) async {
    if (loading) return null;
    setLoadingState(true);
    try {
      final session = await AuthService.instance.signInWithSelfhostEmailPassword(
        email: email,
        password: password,
      );
      await _completeSelfhostSignIn(session, onSignIn);
      return null;
    } catch (e) {
      Logger.debug('Selfhost sign in error: $e');
      return e.toString();
    } finally {
      setLoadingState(false);
    }
  }

  Future<String?> onSelfhostRegister({
    required String email,
    required String password,
    String? displayName,
    required Function() onSignIn,
  }) async {
    if (loading) return null;
    setLoadingState(true);
    try {
      final session = await AuthService.instance.registerWithSelfhostEmailPassword(
        email: email,
        password: password,
        displayName: displayName,
      );
      await _completeSelfhostSignIn(session, onSignIn);
      return null;
    } catch (e) {
      Logger.debug('Selfhost register error: $e');
      return e.toString();
    } finally {
      setLoadingState(false);
    }
  }

  Future<void> _completeSelfhostSignIn(SelfhostAuthSession session, Function() onSignIn) async {
    SharedPreferencesUtil().uid = session.uid;
    user = AuthService.instance.currentUser;
    authToken = session.accessToken;
    _requiresReauthentication = false;
    await AuthService.instance.restoreOnboardingState();
    final deletion = await checkAccountDeletion(refresh: true);
    if (currentUid != session.uid) return;
    if (deletion case ApiSuccess<AccountDeletionStatus>(data: final status) when !status.pendingDeletion) {
      NotificationService.instance.saveNotificationToken();
      try {
        final timeZone = (await FlutterTimezone.getLocalTimezone()).identifier;
        unawaited(syncUserTimeZoneServer(timeZone: timeZone));
      } catch (e) {
        Logger.debug('Failed to sync device timezone: $e');
      }
    }
    notifyListeners();
    onSignIn();
  }

  Future<void> onLocalDevSignIn(Function() onSignIn) async {
    AppSnackbar.showSnackbarError('Sign in with your self-hosted account.');
  }

  Future<void> onGoogleSignIn(Function() onSignIn) async {
    AppSnackbar.showSnackbarError('Google sign-in is disabled in self-hosted builds.');
  }

  Future<void> onAppleSignIn(Function() onSignIn) async {
    AppSnackbar.showSnackbarError('Apple sign-in is disabled in self-hosted builds.');
  }

  void openTermsOfService() {
    _launchUrl('https://www.omi.me/pages/terms-of-service');
  }

  void openPrivacyPolicy() {
    _launchUrl('https://www.omi.me/pages/privacy');
  }

  void _launchUrl(String url) async {
    final uri = Uri.tryParse(url);
    if (uri == null) return;
    await launchUrl(uri, mode: LaunchMode.inAppBrowserView);
  }

  Future<void> linkWithGoogle() async {}

  Future<void> linkWithApple() async {}

  Future<bool> migrateAppOwnerId(String oldId, String sourceToken, AuthSessionSnapshot destination) async {
    return await apps_api.migrateAppOwnerId(oldId, sourceToken, destination: destination);
  }
}
