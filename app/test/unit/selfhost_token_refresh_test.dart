import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:omi/backend/preferences.dart';
import 'package:omi/services/auth/auth_token_result.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/auth_service.dart';

String _makeJwt({required DateTime exp}) {
  final header = base64Url.encode(utf8.encode(jsonEncode({'alg': 'HS256', 'typ': 'JWT'}))).replaceAll('=', '');
  final payload = base64Url
      .encode(utf8.encode(jsonEncode({
        'sub': 'user-1',
        'uid': 'user-1',
        'exp': exp.millisecondsSinceEpoch ~/ 1000,
      })))
      .replaceAll('=', '');
  return '$header.$payload.sig';
}

class _CountingTokenGateway implements AuthTokenGateway {
  _CountingTokenGateway({required this.user, required this.nextToken});

  AuthUserSnapshot? user;
  RefreshedAuthToken nextToken;
  int refreshCalls = 0;

  @override
  AuthUserSnapshot? get currentUser => user;

  @override
  Future<RefreshedAuthToken?> forceRefresh() async {
    refreshCalls++;
    return nextToken;
  }

  @override
  Future<void> signOut() async {
    user = null;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    await SharedPreferencesUtil.init();
  });

  test('Selfhost AuthService.getIdToken returns fresh cached JWT without calling forceRefresh', () async {
    final freshJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 45)));
    final refreshedJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 60)));
    SharedPreferencesUtil().authToken = freshJwt;

    final gateway = _CountingTokenGateway(
      user: const AuthUserSnapshot(uid: 'user-1', email: 'owner@example.com'),
      nextToken: RefreshedAuthToken(
        token: refreshedJwt,
        expirationTime: DateTime.now().add(const Duration(minutes: 60)),
      ),
    );
    final auth = AuthService.forTesting(
      tokenGateway: gateway,
      reuseFreshCachedSelfhostToken: true,
    );

    final token = await auth.getIdToken();
    expect(token, freshJwt);
    expect(gateway.refreshCalls, 0);
  });

  test('Selfhost AuthService.getIdToken refreshes when cached JWT is within 5 minutes of expiry', () async {
    final nearExpiryJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 2)));
    final refreshedJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 60)));
    SharedPreferencesUtil().authToken = nearExpiryJwt;

    final gateway = _CountingTokenGateway(
      user: const AuthUserSnapshot(uid: 'user-1', email: 'owner@example.com'),
      nextToken: RefreshedAuthToken(
        token: refreshedJwt,
        expirationTime: DateTime.now().add(const Duration(minutes: 60)),
      ),
    );
    final auth = AuthService.forTesting(
      tokenGateway: gateway,
      reuseFreshCachedSelfhostToken: true,
    );

    final token = await auth.getIdToken();
    expect(token, refreshedJwt);
    expect(gateway.refreshCalls, 1);
  });

  test('SelfhostAuthTokenGateway.forceRefresh coalesces concurrent calls into one HTTP refresh', () async {
    final completer = Completer<http.Response>();
    var httpCalls = 0;
    final mockHttp = MockClient((request) async {
      if (request.url.path.endsWith('/v1/auth/refresh')) {
        httpCalls++;
        return completer.future;
      }
      return http.Response('{}', 200);
    });

    final client = SelfhostAuthClient(
      httpClient: mockHttp,
      baseUrlProvider: () => 'https://remind.example.com/',
    );
    final gateway = SelfhostAuthTokenGateway.instance;
    gateway.configureClientForTesting(client);

    final initialJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 1)));
    final nextJwt = _makeJwt(exp: DateTime.now().add(const Duration(minutes: 60)));
    await gateway.establishSession(SelfhostAuthSession(
      uid: 'user-1',
      accessToken: initialJwt,
      refreshToken: 'omi_rt.user-1.initial_refresh_secret_value_123456',
      expirationTime: DateTime.now().add(const Duration(minutes: 1)),
    ));

    final f1 = gateway.forceRefresh();
    final f2 = gateway.forceRefresh();
    final f3 = gateway.forceRefresh();

    await Future<void>.delayed(Duration.zero);
    expect(httpCalls, 1);

    completer.complete(http.Response(
      jsonEncode({
        'uid': 'user-1',
        'access_token': nextJwt,
        'refresh_token': 'omi_rt.user-1.rotated_refresh_secret_value_789012',
        'expires_in': 3600,
      }),
      200,
    ));

    final results = await Future.wait([f1, f2, f3]);
    expect(httpCalls, 1);
    for (final r in results) {
      expect(r?.token, nextJwt);
    }

    await gateway.signOut();
  });
}
