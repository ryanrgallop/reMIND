import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:omi/backend/http/api/account_deletion.dart';
import 'package:omi/backend/http/api_result.dart';
import 'package:omi/backend/http/shared.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/env.dart';
import 'package:omi/env/environment_profile.dart';
import 'package:omi/l10n/app_localizations.dart';
import 'package:omi/pages/settings/restore_account.dart';
import 'package:omi/pages/settings/settings_search_index.dart';
import 'package:omi/pages/settings/sign_out.dart';
import 'package:omi/services/auth/selfhost_auth_service.dart';
import 'package:omi/services/connectivity_service.dart';
import 'package:omi/ui/selfhost/remind_brand.dart';
import 'package:omi/ui/ui.dart';

void main() {
  tearDown(Env.clearApiBaseUrlOverrideForTesting);

  test('BackendUrlOverride parses private, .local, and public HTTPS URLs', () {
    expect(BackendUrlOverride.parse('https://omi.example.com').url, 'https://omi.example.com/');
    expect(BackendUrlOverride.parse('http://192.168.1.50:8000').url, 'http://192.168.1.50:8000/');
    expect(BackendUrlOverride.parse('http://omi-server.local:8000').url, 'http://omi-server.local:8000/');
    expect(() => BackendUrlOverride.parse('http://omi.example.com'), throwsFormatException);

    expect(BackendUrlOverride.formatDisplayHost('https://omi.example.com/'), 'omi.example.com');
    expect(BackendUrlOverride.formatDisplayHost('https://omi.example.com:8444/'), 'omi.example.com:8444');
    expect(BackendUrlOverride.formatDisplayHost(''), '');
  });

  test('Sign-out preserves customBackendUrl for server switching', () {
    expect(kPreferencesKeptOnSignOut, contains('customBackendUrl'));
  });

  test('Settings search hides cloud SaaS rows in self-hosted scope', () {
    final en = lookupAppLocalizations(const Locale('en'));
    const selfhostScope = SettingsSearchScope(
      deviceConnected: false,
      supportLinks: true,
      android: true,
      selfhosted: true,
    );
    expect(searchSettings(en, en.planAndUsage, selfhostScope), isEmpty);
    expect(searchSettings(en, en.upgrade, selfhostScope), isEmpty);
    expect(searchSettings(en, en.referralProgram, selfhostScope), isEmpty);
    expect(searchSettings(en, en.whatsNew, selfhostScope), isEmpty);
    expect(searchSettings(en, en.creatorPayouts, selfhostScope), isEmpty);
    expect(searchSettings(en, en.connectAnAgent, selfhostScope), isEmpty);
    expect(searchSettings(en, en.helpCenter, selfhostScope), isEmpty);
    expect(searchSettings(en, en.feedbackBug, selfhostScope), isEmpty);
    expect(searchSettings(en, en.dataProtection, selfhostScope), isNotEmpty);
  });

  test('Self-hosted universal APK allows empty startup URL and updates connectivity probe', () {
    if (!Env.selfhosted) return;

    expect(BackendUrlOverride.runtimeOverrideAllowed, isTrue);
    expect(Env.apiBaseUrl, isEmpty);
    expect(
      () => Env.validateStartupRouting(productionFamily: false, configuredProfile: AppEnvironmentProfile.localDev),
      returnsNormally,
    );
    expect(
      connectivityProbeOptions(
        physicalQualification: false,
        profile: AppEnvironmentProfile.localDev,
        apiBaseUrl: '',
      ),
      isEmpty,
    );

    expect(BackendUrlOverride.restore('https://omi.example.com'), isTrue);
    expect(Env.apiBaseUrl, 'https://omi.example.com/');
    final options = connectivityProbeOptions(
      physicalQualification: false,
      profile: AppEnvironmentProfile.localDev,
      apiBaseUrl: Env.apiBaseUrl!,
    );
    expect(options.map((o) => o.uri.toString()), ['https://omi.example.com/v1/health']);
  });

  test('BackendUrlOverride.restoreWithSelfhostDefault persists build-time default when prefs are empty', () {
    String? persisted;
    final restored = BackendUrlOverride.restoreWithSelfhostDefault(
      persistedUrl: '',
      defaultSelfhostUrl: 'https://remind.example.com',
      persist: (url) => persisted = url,
      runtimeAllowed: true,
    );
    expect(restored, 'https://remind.example.com/');
    expect(persisted, 'https://remind.example.com/');
    expect(Env.apiBaseUrl, 'https://remind.example.com/');

    // Existing persisted URL is preserved and not overwritten by build-time default.
    String? overwritten;
    final kept = BackendUrlOverride.restoreWithSelfhostDefault(
      persistedUrl: 'https://custom.example.com',
      defaultSelfhostUrl: 'https://remind.example.com',
      persist: (url) => overwritten = url,
      runtimeAllowed: true,
    );
    expect(kept, 'https://custom.example.com/');
    expect(overwritten, isNull);
    expect(Env.apiBaseUrl, 'https://custom.example.com/');
  });

  Widget gateHost(Widget child) => MaterialApp(
        theme: buildOmiTheme(brightness: Brightness.dark),
        localizationsDelegates: const [
          AppLocalizations.delegate,
          GlobalMaterialLocalizations.delegate,
          GlobalWidgetsLocalizations.delegate,
          GlobalCupertinoLocalizations.delegate,
        ],
        supportedLocales: const [Locale('en')],
        home: child,
      );

  testWidgets('AccountDeletionGate prompts for server URL when self-hosted URL is empty', (tester) async {
    OmiColors.active = OmiColors.forBrightness(Brightness.dark);
    var currentUrl = '';
    var checks = 0;
    var restoredCalls = 0;

    await tester.pumpWidget(gateHost(AccountDeletionGate(
      selfhostServerRecovery: true,
      apiBaseUrlProvider: () => currentUrl,
      probeServer: (url) async => SelfhostServerProbe(serverUrl: url, healthy: true, latencyMs: 12),
      applyServerUrl: (url) => currentUrl = url,
      check: ({bool refresh = false}) async {
        checks++;
        return const ApiSuccess(AccountDeletionStatus(pendingDeletion: false));
      },
      productBuilder: (_) => const Text('Product Home'),
      onFinished: () {},
      onRestored: () => restoredCalls++,
    )));
    await tester.pumpAndSettle();

    expect(checks, 0);
    expect(find.byKey(const Key('deletion_gate_server_setup')), findsOneWidget);

    await tester.enterText(find.byKey(const Key('deletion_gate_server_url_field')), 'https://remind.example.com');
    await tester.tap(find.byKey(const Key('deletion_gate_connect_server')));
    await tester.pumpAndSettle();

    expect(currentUrl, 'https://remind.example.com/');
    expect(checks, 1);
    expect(restoredCalls, 1);
    expect(find.text('Product Home'), findsOneWidget);
  });

  testWidgets('AccountDeletionGate signs out before switching to a different server host', (tester) async {
    OmiColors.active = OmiColors.forBrightness(Brightness.dark);
    var currentUrl = 'https://old.example.com/';
    var checks = 0;
    final events = <String>[];

    await tester.pumpWidget(gateHost(AccountDeletionGate(
      selfhostServerRecovery: true,
      apiBaseUrlProvider: () => currentUrl,
      probeServer: (url) async => SelfhostServerProbe(serverUrl: url, healthy: true, latencyMs: 10),
      onHostChangedSignOut: () async {
        events.add('signOut:$currentUrl');
      },
      applyServerUrl: (url) {
        events.add('apply:$url');
        currentUrl = url;
      },
      check: ({bool refresh = false}) async {
        checks++;
        return const ApiFailure(ApiProblem(ApiProblemKind.transport));
      },
      productBuilder: (_) => const Text('Product Home'),
      onFinished: () {},
      onRestored: () {},
    )));
    await tester.pumpAndSettle();

    expect(checks, 1);
    expect(find.byKey(const Key('deletion_status_retry')), findsOneWidget);
    expect(find.byKey(const Key('deletion_gate_change_server')), findsOneWidget);

    await tester.tap(find.byKey(const Key('deletion_gate_change_server')));
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('deletion_gate_server_url_field')), 'https://new.example.com');
    await tester.tap(find.byKey(const Key('deletion_gate_connect_server')));
    await tester.pumpAndSettle();

    expect(currentUrl, 'https://new.example.com/');
    expect(events, ['signOut:https://old.example.com/', 'apply:https://new.example.com/']);
    // Must not send the old server's JWT to the new host after signing out.
    expect(checks, 1);
  });

  testWidgets('AccountDeletionGate reconnects to same server host without signing out', (tester) async {
    OmiColors.active = OmiColors.forBrightness(Brightness.dark);
    var currentUrl = 'https://same.example.com/';
    var checks = 0;
    var signOuts = 0;

    await tester.pumpWidget(gateHost(AccountDeletionGate(
      selfhostServerRecovery: true,
      apiBaseUrlProvider: () => currentUrl,
      probeServer: (url) async => SelfhostServerProbe(serverUrl: url, healthy: true, latencyMs: 10),
      onHostChangedSignOut: () async => signOuts++,
      applyServerUrl: (url) => currentUrl = url,
      check: ({bool refresh = false}) async {
        checks++;
        if (checks == 1) {
          return const ApiFailure(ApiProblem(ApiProblemKind.transport));
        }
        return const ApiSuccess(AccountDeletionStatus(pendingDeletion: false));
      },
      productBuilder: (_) => const Text('Product Home'),
      onFinished: () {},
      onRestored: () {},
    )));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('deletion_gate_change_server')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('deletion_gate_connect_server')));
    await tester.pumpAndSettle();

    expect(signOuts, 0);
    expect(checks, 2);
    expect(find.text('Product Home'), findsOneWidget);
  });

  test('Self-hosted runtime backend URL override attaches auth only for configured origin', () {
    if (!Env.selfhostedAuth) return;

    Env.overrideApiBaseUrl('https://remind.example.com:8444/');
    expect(Env.hasApiBaseUrlOverride, isTrue);
    expect(isRequiredAuthCheckForTesting('https://remind.example.com:8444/v1/users/deletion-status'), isTrue);
    expect(isRequiredAuthCheckForTesting('wss://remind.example.com:8444/v4/listen'), isTrue);
    expect(isRequiredAuthCheckForTesting('https://remind.example.com/v1/users/deletion-status'), isFalse);
    expect(isRequiredAuthCheckForTesting('https://evil.example.com:8444/v1/users/deletion-status'), isFalse);
  });

  testWidgets('Const reMIND header sheen and status pill repaint immediately on light/dark toggle', (tester) async {
    Env.overrideApiBaseUrl('');
    final navKey = GlobalKey<NavigatorState>();
    final modeNotifier = ValueNotifier<ThemeMode>(ThemeMode.dark);
    addTearDown(modeNotifier.dispose);

    await tester.pumpWidget(
      ValueListenableBuilder<ThemeMode>(
        valueListenable: modeNotifier,
        builder: (context, mode, _) {
          final brightness = mode == ThemeMode.dark ? Brightness.dark : Brightness.light;
          OmiColors.active = OmiColors.forBrightness(brightness);
          return MaterialApp(
            navigatorKey: navKey,
            theme: buildOmiTheme(brightness: Brightness.light),
            darkTheme: buildOmiTheme(brightness: Brightness.dark),
            themeMode: mode,
            builder: (context, child) => KeyedSubtree(key: ValueKey(brightness), child: child!),
            home: const Scaffold(
              body: Stack(
                children: [
                  Positioned(top: 0, left: 0, right: 0, height: 160, child: RemindTopSheen()),
                  Positioned(top: 160, left: 0, right: 0, height: 120, child: RemindHorizonBackdrop(showGrid: false)),
                  Center(
                    child: RemindGradientFrame(
                      child: Padding(
                        padding: EdgeInsets.all(8),
                        child: RemindServerStatusPill(),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          );
        },
      ),
    );
    await tester.pumpAndSettle();

    Color sheenTopColor() {
      final box = tester.widgetList<DecoratedBox>(
        find.descendant(of: find.byType(RemindTopSheen), matching: find.byType(DecoratedBox)),
      ).first;
      final gradient = (box.decoration as BoxDecoration).gradient! as LinearGradient;
      return gradient.colors.first;
    }

    Color pillBackgroundColor() {
      final container = tester.widget<Container>(
        find.descendant(
          of: find.byKey(const ValueKey('home_server_status_pill')),
          matching: find.byType(Container),
        ).first,
      );
      return (container.decoration! as BoxDecoration).color!;
    }

    expect(sheenTopColor(), const Color(0xFF281452));
    expect(pillBackgroundColor(), OmiPalette.dark.surface1);

    modeNotifier.value = ThemeMode.light;
    await tester.pumpAndSettle();

    expect(sheenTopColor(), const Color(0xFFE8DBF5));
    expect(pillBackgroundColor(), OmiPalette.light.surface1);

    modeNotifier.value = ThemeMode.dark;
    await tester.pumpAndSettle();

    expect(sheenTopColor(), const Color(0xFF281452));
    expect(pillBackgroundColor(), OmiPalette.dark.surface1);
  });
}
