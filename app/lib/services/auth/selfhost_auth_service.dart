import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'package:omi/backend/preferences.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/services/auth/auth_token_result.dart';
import 'package:omi/utils/logger.dart';

class SelfhostAuthException implements Exception {
  const SelfhostAuthException(this.statusCode, this.message);

  final int statusCode;
  final String message;

  @override
  String toString() => message;
}

class SelfhostAuthTerminalException implements Exception {
  const SelfhostAuthTerminalException(this.code, [this.message = '']);

  final String code;
  final String message;

  @override
  String toString() => message.isNotEmpty ? message : code;
}

final class SelfhostAuthMode {
  const SelfhostAuthMode({
    required this.mode,
    required this.allowSignup,
    required this.singleUser,
    required this.hasUsers,
    required this.canRegister,
    this.googleOauthConfigured = false,
  });

  final String mode;
  final bool allowSignup;
  final bool singleUser;
  final bool hasUsers;
  final bool canRegister;
  final bool googleOauthConfigured;

  factory SelfhostAuthMode.fromJson(Map<String, dynamic> json) => SelfhostAuthMode(
        mode: json['mode'] as String? ?? 'native',
        allowSignup: json['allow_signup'] as bool? ?? true,
        singleUser: json['single_user'] as bool? ?? false,
        hasUsers: json['has_users'] as bool? ?? false,
        canRegister: json['can_register'] as bool? ?? true,
        googleOauthConfigured: json['google_oauth_configured'] as bool? ?? false,
      );
}

final class SelfhostServerProbe {
  const SelfhostServerProbe({
    required this.serverUrl,
    required this.healthy,
    required this.latencyMs,
    this.authMode,
    this.error,
  });

  final String serverUrl;
  final bool healthy;
  final int latencyMs;
  final SelfhostAuthMode? authMode;
  final String? error;
}

final class SelfhostAuthSession {
  const SelfhostAuthSession({
    required this.uid,
    required this.accessToken,
    required this.refreshToken,
    required this.expirationTime,
    this.email,
    this.displayName,
  });

  final String uid;
  final String accessToken;
  final String refreshToken;
  final DateTime expirationTime;
  final String? email;
  final String? displayName;

  factory SelfhostAuthSession.fromJson(Map<String, dynamic> json) {
    final accessToken = (json['access_token'] as String?) ?? (json['id_token'] as String?) ?? '';
    final refreshToken = json['refresh_token'] as String? ?? '';
    final uid = json['uid'] as String? ?? '';
    if (uid.isEmpty || accessToken.isEmpty || refreshToken.isEmpty) {
      throw const FormatException('Incomplete auth token response from server');
    }
    DateTime? parsedExpiry;
    final expiresAtRaw = json['expires_at'] as String?;
    if (expiresAtRaw != null && expiresAtRaw.isNotEmpty) {
      parsedExpiry = DateTime.tryParse(expiresAtRaw);
    }
    final expiresIn = (json['expires_in'] as num?)?.toInt() ?? 3600;
    final expirationTime = parsedExpiry ?? DateTime.now().add(Duration(seconds: expiresIn));
    return SelfhostAuthSession(
      uid: uid,
      accessToken: accessToken,
      refreshToken: refreshToken,
      expirationTime: expirationTime,
      email: json['email'] as String?,
      displayName: json['display_name'] as String?,
    );
  }
}

class SelfhostAuthClient {
  SelfhostAuthClient({http.Client? httpClient, String? Function()? baseUrlProvider})
      : _client = httpClient ?? http.Client(),
        _baseUrlProvider = baseUrlProvider ?? (() => Env.authApiBaseUrl);

  static const Duration _requestTimeout = Duration(seconds: 12);

  final http.Client _client;
  final String? Function() _baseUrlProvider;

  Uri _endpoint(String path) {
    final raw = (_baseUrlProvider() ?? '').trim();
    if (raw.isEmpty) {
      throw const SelfhostAuthException(0, 'Server URL is not configured.');
    }
    final normalized = raw.endsWith('/') ? raw : '$raw/';
    return Uri.parse('${normalized}$path');
  }

  static String _extractErrorMessage(String body, int statusCode) {
    try {
      final decoded = jsonDecode(body);
      if (decoded is Map<String, dynamic>) {
        final detail = decoded['detail'];
        if (detail is String && detail.isNotEmpty) return detail;
        if (detail is Map && detail['message'] is String) {
          return detail['message'] as String;
        }
      }
    } catch (_) {}
    return 'Authentication request failed (HTTP $statusCode).';
  }

  Future<SelfhostAuthMode> fetchMode() async {
    final response = await _client.get(_endpoint('v1/auth/mode')).timeout(_requestTimeout);
    if (response.statusCode != 200) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthMode.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<SelfhostAuthSession> login({required String email, required String password}) async {
    final response = await _client
        .post(
          _endpoint('v1/auth/login'),
          headers: const {'Content-Type': 'application/json'},
          body: jsonEncode({'email': email.trim(), 'password': password}),
        )
        .timeout(_requestTimeout);
    if (response.statusCode != 200) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthSession.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<SelfhostAuthSession> register({
    required String email,
    required String password,
    String? displayName,
  }) async {
    final payload = <String, dynamic>{
      'email': email.trim(),
      'password': password,
      if (displayName != null && displayName.trim().isNotEmpty) 'display_name': displayName.trim(),
    };
    final response = await _client
        .post(
          _endpoint('v1/auth/register'),
          headers: const {'Content-Type': 'application/json'},
          body: jsonEncode(payload),
        )
        .timeout(_requestTimeout);
    if (response.statusCode != 200 && response.statusCode != 201) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthSession.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<SelfhostAuthSession> refresh(String refreshToken) async {
    final response = await _client
        .post(
          _endpoint('v1/auth/refresh'),
          headers: const {'Content-Type': 'application/json'},
          body: jsonEncode({'refresh_token': refreshToken}),
        )
        .timeout(const Duration(seconds: 15));
    if (response.statusCode == HttpStatus.unauthorized || response.statusCode == HttpStatus.forbidden) {
      throw SelfhostAuthTerminalException(
        'user-token-expired',
        _extractErrorMessage(response.body, response.statusCode),
      );
    }
    if (response.statusCode != 200) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthSession.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<SelfhostAuthSession?> createCompanionSession(String accessToken) async {
    final response = await _client
        .post(
          _endpoint('v1/auth/companion-session'),
          headers: {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer $accessToken',
          },
          body: '{}',
        )
        .timeout(const Duration(seconds: 15));
    if (response.statusCode == HttpStatus.notFound ||
        response.statusCode == HttpStatus.methodNotAllowed ||
        response.statusCode == HttpStatus.notImplemented) {
      return null;
    }
    if (response.statusCode != 200 && response.statusCode != 201) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthSession.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<SelfhostServerProbe> probeServer(String serverUrl) async {
    final normalized = BackendUrlOverride.parse(serverUrl).url;
    final stopwatch = Stopwatch()..start();
    try {
      final healthResponse =
          await _client.get(Uri.parse('${normalized}v1/health')).timeout(const Duration(seconds: 8));
      stopwatch.stop();
      if (healthResponse.statusCode != 200) {
        return SelfhostServerProbe(
          serverUrl: normalized,
          healthy: false,
          latencyMs: stopwatch.elapsedMilliseconds,
          error: 'Server health check returned HTTP ${healthResponse.statusCode}.',
        );
      }
      final modeResponse =
          await _client.get(Uri.parse('${normalized}v1/auth/mode')).timeout(const Duration(seconds: 8));
      if (modeResponse.statusCode != 200) {
        return SelfhostServerProbe(
          serverUrl: normalized,
          healthy: false,
          latencyMs: stopwatch.elapsedMilliseconds,
          error: _extractErrorMessage(modeResponse.body, modeResponse.statusCode),
        );
      }
      final mode = SelfhostAuthMode.fromJson(jsonDecode(modeResponse.body) as Map<String, dynamic>);
      return SelfhostServerProbe(
        serverUrl: normalized,
        healthy: true,
        latencyMs: stopwatch.elapsedMilliseconds,
        authMode: mode,
      );
    } on TimeoutException {
      stopwatch.stop();
      return SelfhostServerProbe(
        serverUrl: normalized,
        healthy: false,
        latencyMs: stopwatch.elapsedMilliseconds,
        error: 'Timed out connecting to server.',
      );
    } on SocketException catch (e) {
      stopwatch.stop();
      return SelfhostServerProbe(
        serverUrl: normalized,
        healthy: false,
        latencyMs: stopwatch.elapsedMilliseconds,
        error: 'Could not reach server (${e.message}).',
      );
    } on HandshakeException {
      stopwatch.stop();
      return SelfhostServerProbe(
        serverUrl: normalized,
        healthy: false,
        latencyMs: stopwatch.elapsedMilliseconds,
        error: 'TLS certificate check failed.',
      );
    } catch (e) {
      stopwatch.stop();
      return SelfhostServerProbe(
        serverUrl: normalized,
        healthy: false,
        latencyMs: stopwatch.elapsedMilliseconds,
        error: 'Could not connect to server ($e).',
      );
    }
  }

  Future<SelfhostAuthSession> changePassword({
    required String accessToken,
    required String currentPassword,
    required String newPassword,
  }) async {
    final response = await _client
        .post(
          _endpoint('v1/auth/change-password'),
          headers: {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer $accessToken',
          },
          body: jsonEncode({
            'current_password': currentPassword,
            'new_password': newPassword,
          }),
        )
        .timeout(_requestTimeout);
    if (response.statusCode != 200) {
      throw SelfhostAuthException(response.statusCode, _extractErrorMessage(response.body, response.statusCode));
    }
    return SelfhostAuthSession.fromJson(jsonDecode(response.body) as Map<String, dynamic>);
  }

  Future<void> logout({String? accessToken, String? refreshToken}) async {
    final headers = <String, String>{'Content-Type': 'application/json'};
    if (accessToken != null && accessToken.isNotEmpty) {
      headers['Authorization'] = 'Bearer $accessToken';
    }
    final payload = <String, dynamic>{
      if (refreshToken != null && refreshToken.isNotEmpty) 'refresh_token': refreshToken,
    };
    await _client
        .post(_endpoint('v1/auth/logout'), headers: headers, body: jsonEncode(payload))
        .timeout(const Duration(seconds: 5));
  }
}

final class SelfhostAuthTokenGateway implements AuthTokenGateway {
  SelfhostAuthTokenGateway._();

  static final SelfhostAuthTokenGateway instance = SelfhostAuthTokenGateway._();

  SelfhostAuthClient _client = SelfhostAuthClient();
  final StreamController<AuthUserSnapshot?> _authStateController = StreamController<AuthUserSnapshot?>.broadcast();

  AuthUserSnapshot? _currentUser;
  String _refreshToken = '';
  Future<RefreshedAuthToken?>? _refreshInFlight;

  @override
  AuthUserSnapshot? get currentUser => _currentUser;

  Stream<AuthUserSnapshot?> get authStateChanges => _authStateController.stream;

  void configureClientForTesting(SelfhostAuthClient client) {
    _client = client;
  }

  Future<void> restorePersistedSession() async {
    final prefs = SharedPreferencesUtil();
    final uid = prefs.uid;
    final accessToken = prefs.authToken;
    _refreshToken = await SharedPreferencesUtil.getSelfhostRefreshToken();
    if (uid.isNotEmpty && (accessToken.isNotEmpty || _refreshToken.isNotEmpty)) {
      final fullName = prefs.fullName;
      _currentUser = AuthUserSnapshot(
        uid: uid,
        email: prefs.email.isEmpty ? null : prefs.email,
        displayName: fullName.isEmpty ? null : fullName,
      );
    } else {
      _currentUser = null;
    }
    _authStateController.add(_currentUser);
  }

  Future<void> establishSession(SelfhostAuthSession session) async {
    final prefs = SharedPreferencesUtil();
    _refreshToken = session.refreshToken;
    await SharedPreferencesUtil.setSelfhostRefreshToken(session.refreshToken);
    prefs.uid = session.uid;
    prefs.authToken = session.accessToken;
    prefs.tokenExpirationTime = session.expirationTime.millisecondsSinceEpoch;
    if (session.email != null && session.email!.isNotEmpty) {
      prefs.email = session.email!;
    }
    if (session.displayName != null && session.displayName!.trim().isNotEmpty) {
      _applyDisplayNameToPrefs(session.displayName!.trim());
    }
    _currentUser = AuthUserSnapshot(
      uid: session.uid,
      email: session.email ?? (prefs.email.isEmpty ? null : prefs.email),
      displayName: session.displayName ?? (prefs.fullName.isEmpty ? null : prefs.fullName),
    );
    _authStateController.add(_currentUser);
  }

  void updateDisplayName(String fullName) {
    final trimmed = fullName.trim();
    if (trimmed.isEmpty) return;
    _applyDisplayNameToPrefs(trimmed);
    final current = _currentUser;
    if (current != null) {
      _currentUser = AuthUserSnapshot(
        uid: current.uid,
        email: current.email,
        displayName: trimmed,
        isAnonymous: current.isAnonymous,
      );
      _authStateController.add(_currentUser);
    }
  }

  static void _applyDisplayNameToPrefs(String fullName) {
    final parts = fullName.split(RegExp(r'\s+')).where((p) => p.isNotEmpty).toList();
    if (parts.isEmpty) return;
    SharedPreferencesUtil().givenName = parts.first;
    SharedPreferencesUtil().familyName = parts.length > 1 ? parts.sublist(1).join(' ') : '';
  }

  Future<SelfhostAuthSession?> createCompanionSession({required String accessToken}) async {
    if (accessToken.trim().isEmpty) return null;
    return _client.createCompanionSession(accessToken.trim());
  }

  @override
  Future<RefreshedAuthToken?> forceRefresh() {
    final existing = _refreshInFlight;
    if (existing != null) return existing;
    final future = _forceRefreshOnce();
    _refreshInFlight = future;
    future.whenComplete(() {
      if (identical(_refreshInFlight, future)) {
        _refreshInFlight = null;
      }
    });
    return future;
  }

  Future<RefreshedAuthToken?> _forceRefreshOnce() async {
    if (_refreshToken.isEmpty) {
      _refreshToken = await SharedPreferencesUtil.getSelfhostRefreshToken();
    }
    if (_refreshToken.isEmpty) {
      return null;
    }
    try {
      final session = await _client.refresh(_refreshToken);
      await establishSession(session);
      return RefreshedAuthToken(token: session.accessToken, expirationTime: session.expirationTime);
    } on SelfhostAuthTerminalException {
      _currentUser = null;
      _refreshToken = '';
      await SharedPreferencesUtil.setSelfhostRefreshToken('');
      _authStateController.add(null);
      rethrow;
    }
  }

  @override
  Future<void> signOut() async {
    final token = SharedPreferencesUtil().authToken;
    final refreshToken = _refreshToken.isNotEmpty ? _refreshToken : await SharedPreferencesUtil.getSelfhostRefreshToken();
    if (token.isNotEmpty || refreshToken.isNotEmpty) {
      try {
        await _client.logout(accessToken: token, refreshToken: refreshToken);
      } catch (e) {
        Logger.debug('Selfhost logout request ignored: $e');
      }
    }
    _currentUser = null;
    _refreshToken = '';
    _refreshInFlight = null;
    await SharedPreferencesUtil.setSelfhostRefreshToken('');
    SharedPreferencesUtil().clearUserDisplayCache();
    _authStateController.add(null);
  }
}
