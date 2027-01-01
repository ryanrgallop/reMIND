// App bootstrap: main() wraps runApp in a staged _start() that falls back to
// BootRecoveryApp / StartupFailureApp instead of leaving a black screen.
//
// Launch must never wedge on the native storyboard -- a failed init step
// renders a retry surface rather than exiting -- and background entry points
// (Firebase messaging, on-device overflow) initialize only their own slice of
// the app instead of the full UI tree.
import 'package:omi/services/on_device/on_device_background.dart';
import 'package:omi/services/onboarding_sync_runtime.dart';
import 'package:omi/env/physical_qualification.dart';
import 'dart:async';
import 'package:omi/services/telemetry/client_telemetry.dart';
import 'package:omi/services/telemetry/client_telemetry_flags.dart';
import 'package:omi/services/telemetry/client_telemetry_transport.dart';
import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:omi/services/dev_controls/semantic_controls.dart';
import 'package:marionette_flutter/marionette_flutter.dart';

import 'package:omi/gen/pigeon_communicator.g.dart';
import 'package:omi/services/bridges/ble_bridge.dart';
import 'package:omi/services/sync_health_watchdog.dart';
import 'package:omi/services/app_review_service.dart';
import 'package:omi/services/account_cutover/account_cutover_runtime.dart';
import 'package:omi/widgets/bluetooth_guidance_listener.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:opus_dart/opus_dart.dart';
import 'package:opus_flutter/opus_flutter.dart' as opus_flutter;
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:talker_flutter/talker_flutter.dart';

import 'package:omi/app_globals.dart';
import 'package:omi/backend/http/conversation_api_contract.dart';
import 'package:omi/backend/http/shared.dart';
import 'package:omi/backend/preferences.dart';
import 'package:omi/coordinators/provider_capture_external_actions.dart';
import 'package:omi/core/app_shell.dart';
import 'package:omi/env/backend_url_override.dart';
import 'package:omi/env/dev_env.dart';
import 'package:omi/env/env.dart';
import 'package:omi/env/environment_profile.dart';
import 'package:omi/env/prod_env.dart';
import 'package:omi/flavors.dart';
import 'package:omi/startup_auth.dart';
import 'package:omi/startup_failure_app.dart';
import 'package:omi/startup_routing.dart';
import 'package:omi/startup/boot_crash_handlers.dart';
import 'package:omi/startup/boot_journal.dart';
import 'package:omi/startup/boot_recovery.dart';
import 'package:omi/startup/boot_recovery_app.dart';
import 'package:omi/startup/startup_error_router.dart';
import 'package:omi/l10n/app_localizations.dart';
import 'package:omi/pages/apps/providers/add_app_provider.dart';
import 'package:omi/pages/conversation_detail/conversation_detail_provider.dart';
import 'package:omi/pages/payments/payment_method_provider.dart';
import 'package:omi/backend/http/action_items_api_contract.dart';
import 'package:omi/providers/action_items_provider.dart';
import 'package:omi/providers/announcement_provider.dart';
import 'package:omi/providers/appearance_provider.dart';
import 'package:omi/providers/app_provider.dart';
import 'package:omi/providers/approvals_provider.dart';
import 'package:omi/providers/auth_provider.dart';
import 'package:omi/providers/capture_provider.dart';
import 'package:omi/services/capture/capture_composition.dart';
import 'package:omi/services/siri_integration.dart';
import 'package:omi/services/capture/local_segment_store.dart';
import 'package:omi/providers/connectivity_provider.dart';
import 'package:omi/providers/conversation_provider.dart';
import 'package:omi/providers/conversation_task_presence_provider.dart';
import 'package:omi/providers/conversations_v3_provider.dart';
import 'package:omi/providers/episode_provider.dart';
import 'package:omi/providers/external_agents_provider.dart';
import 'package:omi/providers/home_feed_provider.dart';
import 'package:omi/providers/device_provider.dart';
import 'package:omi/providers/folder_provider.dart';
import 'package:omi/providers/goals_provider.dart';
import 'package:omi/providers/home_provider.dart';
import 'package:omi/providers/integration_provider.dart';
import 'package:omi/providers/messaging_channels_provider.dart';
import 'package:omi/providers/local_recordings_provider.dart';
import 'package:omi/providers/locale_provider.dart';
import 'package:omi/providers/mcp_provider.dart';
import 'package:omi/providers/memories_provider.dart';
import 'package:omi/providers/message_provider.dart';
import 'package:omi/providers/onboarding_provider.dart';
import 'package:omi/providers/people_provider.dart';
import 'package:omi/providers/speaker_tag_prompts_provider.dart';
import 'package:omi/providers/review_provider.dart';
import 'package:omi/providers/sync_provider.dart';
import 'package:omi/providers/task_integration_provider.dart';
import 'package:omi/providers/usage_provider.dart';
import 'package:omi/providers/user_provider.dart';
import 'package:omi/providers/voice_recorder_provider.dart';
import 'package:omi/providers/wear_device_provider.dart';
import 'package:omi/providers/phone_call_provider.dart';
import 'package:omi/services/auth_service.dart';
import 'package:omi/ui/omi_theme.dart';
import 'package:omi/ui/omi_tokens.dart';
import 'package:omi/services/notifications.dart';
import 'package:omi/services/devices/connectors/limitless_connection.dart';
import 'package:omi/services/services.dart';
import 'package:omi/services/wals.dart';
import 'package:omi/utils/analytics/app_session_telemetry.dart';
import 'package:omi/utils/analytics/phone_battery_sample_telemetry.dart';
import 'package:omi/utils/analytics/mobile_performance_telemetry.dart';
import 'package:omi/utils/analytics/analytics_manager.dart';
import 'package:omi/utils/debug_log_manager.dart';
import 'package:omi/utils/debugging/crashlytics_manager.dart';
import 'package:omi/utils/environment_detector.dart';
import 'package:omi/utils/analytics/rage_click_context_tracker.dart';
import 'package:omi/utils/analytics/session_replay.dart';
import 'package:omi/utils/l10n_extensions.dart';
import 'package:omi/utils/logger.dart';
import 'package:omi/utils/platform/platform_service.dart';
import 'package:omi/utils/platform/platform_manager.dart';
import 'package:omi/utils/notification_channel_strings.dart';

@pragma('vm:entry-point')
Future<void> onDeviceOverflowBackground() => runOnDeviceBackground(initialize: () async {
      initOpus(await opus_flutter.load());
    });

/// Set once [ServiceManager.init] has run: it refuses a second call, and Try Again on the startup
/// failure screen re-runs [_init].
bool _serviceManagerInitialized = false;

final StartupErrorRouter _startupErrorRouter = StartupErrorRouter(
  report: (error, stack, {required fatal, required origin}) {
    unawaited(_reportBootCrash('platform_error', error, stack, fatal: fatal, errorOrigin: origin));
  },
);

Future<void> _reportBootCrash(
  String kind,
  Object error,
  StackTrace? stack, {
  FlutterErrorDetails? details,
  bool fatal = true,
  String errorOrigin = 'boot',
}) async {
  if (PhysicalQualification.enabled) return;
  unawaited(AppReviewService().recordBadExperience(AppReviewBadExperience.fatalError));
  try {
    await BootJournal.instance.record(kind, 'observed', error: error);
    final breadcrumbs = await BootJournal.instance.breadcrumbs();
    debugPrint('Boot diagnostics ($errorOrigin): $breadcrumbs');
  } catch (_) {}
}

Future _init() async {
  // Env. A rejected configuration cannot be fixed by retrying; the failure screen says so.
  try {
    if (F.env == Environment.prod) {
      Env.init(ProdEnv());
    } else {
      Env.init(DevEnv());
    }
    Env.validateProfilePairing();
    validateApplicationStartupRouting();
  } catch (error) {
    throw StartupConfigurationError(error);
  }
  await PhysicalQualification.startupStage('isolation', PhysicalQualification.install);

  FlutterForegroundTask.initCommunicationPort();

  LimitlessDeviceConnection.realtimeSuppressionPolicy = () => SharedPreferencesUtil().batchModeEnabled;

  if (!PhysicalQualification.enabled) {
    await BootCrashHandlers.install(
      initialize: CrashlyticsManager.init,
      flutterError: (details) {
        if (PhysicalQualification.enabled) {
          unawaited(
            PhysicalQualification.runtimeEvent('flutter_error', error: details.exception, stack: details.stack),
          );
          return;
        }
        unawaited(_reportBootCrash('flutter_error', details.exception, details.stack, details: details));
        try {
          AnalyticsManager().recordProductError(ProductErrorKind.flutterFramework);
          Logger.instance.talker.handle(details.exception, details.stack);
          DebugLogManager.logError(details.exception, details.stack, 'FlutterError');
        } catch (_) {}
      },
      platformError: (error, stack) {
        if (PhysicalQualification.enabled) {
          unawaited(PhysicalQualification.runtimeEvent('platform_error', error: error, stack: stack));
        } else {
          _startupErrorRouter.handlePlatformError(error, stack);
          try {
            AnalyticsManager().recordProductError(ProductErrorKind.uncaughtDart);
          } catch (_) {}
        }
        return true;
      },
    );
  }

  await PhysicalQualification.startupStage('platform_services', PlatformManager.initializeServices);
  await PhysicalQualification.startupStage('notification_locale', NotificationChannelStrings.loadAppLocale);
  await PhysicalQualification.startupStage('notification_service', NotificationService.instance.initialize);

  await PhysicalQualification.startupStage('shared_preferences', SharedPreferencesUtil.init);
  // Persisted override must be live before self-hosted auth restore, auth resolution, and product traffic.
  BackendUrlOverride.restoreWithSelfhostDefault(
    persistedUrl: SharedPreferencesUtil().customBackendUrl,
    defaultSelfhostUrl: Env.defaultSelfhostApiBaseUrl,
    persist: (url) => SharedPreferencesUtil().customBackendUrl = url,
  );
  await PhysicalQualification.startupStage('selfhost_auth_restore', AuthService.instance.restoreSelfhostSession);
  // ConnectivityService snapshots its health-check URLs when ServiceManager
  // initializes, so initialize it only after restoring (or clearing) the
  // persisted override. This also makes release builds pin their flavor URL
  // before the first connectivity probe.
  if (!_serviceManagerInitialized) {
    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
      await const MethodChannel('com.omi/on_device').invokeMethod<void>('awaitBackgroundIdle');
    }
    await PhysicalQualification.startupStage('service_manager_init', () => ServiceManager.init());
    _serviceManagerInitialized = true;
  }
  await PhysicalQualification.startupStage(
    'autoremove_default',
    SharedPreferencesUtil().migrateAutoRemoveSyncedCopiesDefault,
  );
  OnboardingSyncRuntime.initialize();
  SiriIntegration.instance.installEvents();
  // The sync health watchdog's periodic loop: app bootstrap owns the timer
  // (DeviceProvider only wires its evaluation callback, so tests that
  // construct the provider directly never see a pending timer).
  SyncHealthWatchdog.instance.startWatchdog();

  // TestFlight remains a distribution/telemetry signal; production-family
  // builds always use the established production backend.
  if (F.env == Environment.prod) {
    Env.isTestFlight = await EnvironmentDetector.isTestFlight();
  }

  if (PhysicalQualification.enabled) {
    SharedPreferencesUtil().onboardingCompleted = true;
  }

  bool isAuth = await PhysicalQualification.startupStage(
    'resolve_auth',
    () => resolveStartupAuth(() => AuthService.instance.getIdToken()),
  );
  if (isAuth) {
    OnboardingSyncRuntime.wake();
    PlatformManager.instance.analytics.identify(authMethod: 'selfhost');
    // Restore onboarding state from server if not already set locally
    // This handles the case where cached credentials are used on startup
    if (!SharedPreferencesUtil().onboardingCompleted) {
      await PhysicalQualification.startupStage('restore_onboarding', AuthService.instance.restoreOnboardingState);
    }
    // Fail-closed cutover gate before product traffic / offline uploads.
    // Anonymous Firebase sessions are not cutover product owners.
    final bootstrapUser = AuthService.instance.currentUser;
    if (bootstrapUser != null && !bootstrapUser.isAnonymous) {
      await PhysicalQualification.startupStage(
        'bind_owner',
        () => AccountCutoverRuntime.instance.bindAuthenticatedOwner(bootstrapUser.uid),
      );
    }
  }
  initOpus(await PhysicalQualification.startupStage<dynamic>('opus_load', opus_flutter.load));

  // Register native BLE bridge
  if (PhysicalQualification.enabled) {
    BleFlutterApi.setUp(BleBridge.instance);
    BleBridge.instance.stateRestoredCallback = (List<String> peripheralUuids) {
      Logger.debug('main: restored ${peripheralUuids.length} BLE peripherals');
    };
  } else {
    await PhysicalQualification.startupStage('ble_setup', () async {
      BleFlutterApi.setUp(BleBridge.instance);
      BleBridge.instance.stateRestoredCallback = (List<String> peripheralUuids) {
        Logger.debug('main: restored ${peripheralUuids.length} BLE peripherals');
      };
    });
  }
  if (PhysicalQualification.enabled) {
    await PhysicalQualification.startupStage('crash_reporter', CrashlyticsManager.init);
  }
  if (isAuth) {
    PlatformManager.instance.crashReporter.identifyUser(
      AuthService.instance.currentUser?.email ?? SharedPreferencesUtil().email,
      SharedPreferencesUtil().fullName,
      SharedPreferencesUtil().uid,
    );
  }
  if (!PhysicalQualification.enabled) {
    AnalyticsManager().bindIdentity(AuthService.instance.currentUid);
  } else {
    FlutterError.onError = (details) {
      unawaited(PhysicalQualification.runtimeEvent('flutter_error', error: details.exception, stack: details.stack));
    };
    PlatformDispatcher.instance.onError = (error, stack) {
      unawaited(PhysicalQualification.runtimeEvent('platform_error', error: error, stack: stack));
      return true;
    };
  }
  await PhysicalQualification.startupStage('service_manager_start', ServiceManager.instance().start);
  return;
}

/// Runs start-up and shows the app, or the failure screen (whose Try Again calls this again).
Future<void> _start({bool forceFull = false}) async {
  BootRecovery? recovery;
  try {
    if (!PhysicalQualification.enabled) {
      _startupErrorRouter.beginStartup();
      recovery = BootRecovery(await SharedPreferences.getInstance());
      await recovery.countInterruptedBoot(BootJournal.instance);
      await BootJournal.instance.record('boot', 'begin');
      await recovery.recordSchemaUpgradeIfNeeded(BootJournal.instance);
      BootRecovery.safeModeActive = !forceFull && recovery.shouldRecover;
      if (BootRecovery.safeModeActive) {
        await BootJournal.instance.record('safe_boot', 'begin');
        await BootJournal.instance.record('full_startup', 'paused');
        try {
          AnalyticsManager().track('Mobile Recovery Mode Entered', properties: {'stage': recovery.failingStage});
        } catch (_) {}
        await BootJournal.instance.record('safe_boot', 'completed');
        await BootJournal.instance.record('boot', 'completed');
        runApp(BootRecoveryApp(onRetry: () => _start(forceFull: true)));
        return;
      }
    }
    await _init();
    if (!PhysicalQualification.enabled) {
      await recovery!.fullBootSucceeded();
      await BootJournal.instance.record('boot', 'completed');
    }
  } catch (error, stack) {
    if (!PhysicalQualification.enabled) await BootJournal.instance.record('boot', 'interrupted');
    if (PhysicalQualification.enabled) {
      unawaited(PhysicalQualification.runtimeEvent('startup_error', error: error, stack: stack));
    }
    // Startup failed before the first frame. Without this the launch
    // storyboard stays on screen forever: runApp() is never reached, and the
    // zone handler below only calls debugPrint, which goes nowhere in
    // profile/release builds. A misconfigured OMI_API_BASE_URL cost about a
    // day of investigation for exactly this reason — the app looked hung
    // when it had in fact thrown a precise, actionable StateError.
    if (!PhysicalQualification.enabled) unawaited(_reportBootCrash('startup_error', error, stack));
    if (!PhysicalQualification.enabled) {
      try {
        AnalyticsManager().recordProductError(ProductErrorKind.startup);
      } catch (_) {}
    }
    if (!PhysicalQualification.enabled && BootRecovery.countsFailure(error)) {
      try {
        recovery ??= BootRecovery(await SharedPreferences.getInstance());
        final stage = BootJournal.instance.failureStage;
        final failures = await recovery.failed(stage);
        if (failures >= 3 && !BootRecovery.safeModeActive) {
          BootRecovery.safeModeActive = true;
          await BootJournal.instance.record('safe_boot', 'begin');
          await BootJournal.instance.record('full_startup', 'paused');
          try {
            AnalyticsManager().track('Mobile Recovery Mode Entered', properties: {'stage': stage});
          } catch (_) {}
          await BootJournal.instance.record('safe_boot', 'completed');
          await BootJournal.instance.record('boot', 'completed');
          runApp(BootRecoveryApp(onRetry: () => _start(forceFull: true)));
          return;
        }
        if (BootRecovery.safeModeActive) {
          await BootJournal.instance.record('safe_boot', 'failed', error: error);
          runApp(BootRecoveryApp(onRetry: () => _start(forceFull: true)));
          return;
        }
      } catch (recoveryError) {
        await BootJournal.instance.record('safe_boot', 'failed', error: recoveryError);
      }
    }
    runApp(StartupFailureApp(error: error, stack: stack, onRetry: () => _start(forceFull: true)));
    return;
  }
  if (PhysicalQualification.enabled) {
    unawaited(PhysicalQualification.runtimeEvent('run_app_scheduled'));
    WidgetsBinding.instance.addPostFrameCallback((_) {
      unawaited(PhysicalQualification.runtimeEvent('first_frame_callback'));
    });
  }
  if (!PhysicalQualification.enabled) _startupErrorRouter.completeStartup();
  runApp(const MyApp());
  unawaited(SiriIntegration.instance.deliverPendingRoute());
  if (PhysicalQualification.enabled) unawaited(PhysicalQualification.runtimeEvent('run_app_returned'));
}

void main() {
  runZonedGuarded(
    () async {
      // Ensure
      if (kDebugMode) {
        MarionetteBinding.ensureInitialized();
        // Typed semantic controls for the seeded-journey lane: same debug VM
        // service transport as Marionette, installed only in eligible
        // local-dev test builds (inert everywhere else, including
        // production-flavor debug builds).
        SemanticControls.instance.installIfEligible();
      } else {
        WidgetsFlutterBinding.ensureInitialized();
      }
      await _start();
    },
    (error, stack) {
      if (PhysicalQualification.enabled) {
        unawaited(PhysicalQualification.runtimeEvent('zone_error', error: error, stack: stack));
      } else {
        _startupErrorRouter.handleZoneError(error, stack);
        try {
          debugPrint('Uncaught error: $error\n$stack');
          AnalyticsManager().recordProductError(ProductErrorKind.uncaughtDart);
        } catch (_) {}
      }
    },
  );
}

class MyApp extends StatefulWidget {
  const MyApp({super.key});

  @override
  State<MyApp> createState() => _MyAppState();

  static _MyAppState of(BuildContext context) => context.findAncestorStateOfType<_MyAppState>()!;

  // The navigator key is necessary to navigate using static methods
  // Delegates to the extracted globalNavigatorKey so files don't need to import main.dart
  static GlobalKey<NavigatorState> get navigatorKey => globalNavigatorKey;
}

class _MyAppState extends State<MyApp> with WidgetsBindingObserver {
  final AppSessionTelemetry _appSessionTelemetry = AppSessionTelemetry();
  late final PhoneBatterySampleTelemetry _phoneBatteryTelemetry = PhoneBatterySampleTelemetry(
    captureContext: () {
      final context = globalNavigatorKey.currentContext;
      if (context == null) return (source: 'unknown', mode: 'unknown');
      final capture = context.read<CaptureProvider>();
      if (capture.isPhoneMicBatchRecording) return (source: 'phone_mic', mode: 'batch');
      if (capture.isPendantBatchRecording) return (source: 'pendant', mode: 'batch');
      final source = capture.liveCaptureSource;
      if (source == null) return (source: 'none', mode: 'none');
      if (source == 'phone') return (source: 'phone_mic', mode: 'live');
      if (source == 'apple_watch') return (source: 'watch', mode: 'live');
      if (source == 'omi' || source == 'friend') return (source: 'pendant', mode: 'live');
      return (source: 'other', mode: 'live');
    },
  );
  late final MobilePerformanceTelemetry _performanceTelemetry = MobilePerformanceTelemetry(
    emit: (name, properties) {
      DebugLogManager.logEvent('mobile_render_diagnostic', {
        for (final entry in properties.entries) entry.key: entry.value,
      });
    },
    identityEpoch: () => AnalyticsManager.identityEpoch,
    diagnosticsEnabled: () => SharedPreferencesUtil().devLogsToFileEnabled,
  );

  @override
  void initState() {
    NotificationUtil.initializeNotificationsEventListeners();
    NotificationUtil.initializeIsolateReceivePort();
    WidgetsBinding.instance.addObserver(this);
    if (!PhysicalQualification.enabled) {
      _appSessionTelemetry.recordColdStart();
      _performanceTelemetry.attach();
      unawaited(_phoneBatteryTelemetry.start());
      PlatformManager.instance.analytics.recordTelemetryHealth();
      if (ClientTelemetryFlags.migrationEnabled) installClientTelemetryTransport();
    }
    if (SharedPreferencesUtil().devLogsToFileEnabled) {
      DebugLogManager.setEnabled(true);
    }

    super.initState();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    if (!PhysicalQualification.enabled) _performanceTelemetry.dispose();
    _phoneBatteryTelemetry.dispose();
    super.dispose();
  }

  @override
  void didChangePlatformBrightness() {
    setState(() {});
  }

  void _deinit() {
    unawaited(OnboardingSyncRuntime.dispose());
    Logger.debug("App > _deinit");
    ServiceManager.instance().deinit();
    ApiClient.dispose();
  }

  Future<void> _refreshAccountCutoverThenWakeUploads() async {
    if (!AuthService.instance.isSignedIn()) {
      await AccountCutoverRuntime.instance.bindAuthenticatedOwner(null);
      return;
    }
    // Apply fresh cutover control before waking WAL recovery so a stale
    // legacy/allow projection cannot admit one offline upload.
    final resumeUser = AuthService.instance.currentUser;
    final resumeOwner = (resumeUser != null && !resumeUser.isAnonymous) ? resumeUser.uid : null;
    await AccountCutoverRuntime.instance.bindAuthenticatedOwner(resumeOwner);
    SyncReconciler.instance.onForeground();
    unawaited(SyncUploadGate.instance.reconcileFairUseStatus());
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    super.didChangeAppLifecycleState(state);

    if (state == AppLifecycleState.resumed) {
      OnboardingSyncRuntime.setActive(true);
      if (!PhysicalQualification.enabled) {
        _appSessionTelemetry.recordResumed();
        _performanceTelemetry.onLifecycleState(state);
        PlatformManager.instance.analytics.recordTelemetryHealth();
      }
      unawaited(_refreshAccountCutoverThenWakeUploads());
    } else if (state == AppLifecycleState.inactive || state == AppLifecycleState.hidden) {
      // Dart timers are throttled before `paused` arrives, so the lag
      // watchdog must already be stopped here or the background gap reads as
      // UI stalls on the last visible surface.
      if (!PhysicalQualification.enabled) {
        _performanceTelemetry.onLifecycleState(state);
      }
    } else if (state == AppLifecycleState.paused) {
      OnboardingSyncRuntime.setActive(false);
      ClientTelemetry.instance.onBackground();
      if (!PhysicalQualification.enabled) {
        _appSessionTelemetry.recordBackgrounded();
        _performanceTelemetry.onLifecycleState(state);
      }
      SyncReconciler.instance.onBackground();
      _onAppPaused();
    } else if (state == AppLifecycleState.detached) {
      ClientTelemetry.instance.onBackground();
      _deinit();
    }
  }

  void _onAppPaused() {
    imageCache.clear();
    imageCache.clearLiveImages();
  }

  @override
  Widget build(BuildContext context) {
    return MultiProvider(
      providers: [
        ListenableProvider(create: (context) => ConnectivityProvider()),
        ChangeNotifierProvider(create: (context) => AuthenticationProvider()),
        ChangeNotifierProvider(create: (context) => createProductionConversationProvider()),
        // Recordings and conversations (v3): the per-account switch and the conversation in progress.
        ChangeNotifierProvider(create: (context) => ConversationsV3Provider()),
        ChangeNotifierProvider(create: (context) {
          final v3 = context.read<ConversationsV3Provider>();
          return HomeFeedProvider()
            ..suppressed = (() => v3.suppressesLegacy)
            ..observeConversations(context.read<ConversationProvider>());
        }),
        ListenableProvider(create: (context) => AppProvider()),
        ChangeNotifierProvider(create: (context) => PeopleProvider()),
        ChangeNotifierProvider(create: (context) => SpeakerTagPromptsProvider()),
        ChangeNotifierProvider(create: (context) => ReviewProvider()),
        // Live episodes overlay; reads the server capability on first use (Home's live row). Silent
        // for a v3 account, which has no episodes.
        ChangeNotifierProvider(
          create: (context) {
            final v3 = context.read<ConversationsV3Provider>();
            return EpisodeProvider()..suppressed = (() => v3.suppressesLegacy);
          },
        ),
        ChangeNotifierProvider(create: (context) => UsageProvider()),
        ChangeNotifierProvider(create: (context) => ExternalAgentsProvider()),
        ChangeNotifierProvider(create: (context) => ApprovalsProvider()),
        ChangeNotifierProxyProvider2<AppProvider, ExternalAgentsProvider, MessageProvider>(
          create: (context) => MessageProvider(),
          update: (BuildContext context, app, externalAgents, MessageProvider? previous) =>
              (previous
                    ?..updateAppProvider(app)
                    ..updateExternalAgentsProvider(externalAgents)) ??
              (MessageProvider()
                ..updateAppProvider(app)
                ..updateExternalAgentsProvider(externalAgents)),
        ),
        ChangeNotifierProxyProvider5<ConversationProvider, MessageProvider, PeopleProvider, UsageProvider,
            EpisodeProvider, CaptureProvider>(
          create: (context) => composeProductionCaptureProvider(localSegmentStore: LocalSegmentStore.appSupport()),
          update: (BuildContext context, conversation, message, people, usage, episodes, CaptureProvider? previous) {
            final externalActions = ProviderCaptureExternalActions(
              conversationProvider: conversation,
              messageProvider: message,
              peopleProvider: people,
              usageProvider: usage,
              episodeProvider: episodes,
            );
            return (previous?..updateExternalActions(externalActions)) ??
                composeProductionCaptureProvider(
                  externalActions: externalActions,
                  localSegmentStore: LocalSegmentStore.appSupport(),
                );
          },
        ),
        ChangeNotifierProxyProvider<ConversationProvider, LocalRecordingsProvider>(
          create: (context) => LocalRecordingsProvider(),
          update: (BuildContext context, conversation, LocalRecordingsProvider? previous) =>
              (previous?..setConversationProvider(conversation)) ?? LocalRecordingsProvider(),
        ),
        ChangeNotifierProxyProvider2<CaptureProvider, LocalRecordingsProvider, DeviceProvider>(
          create: (context) => DeviceProvider()..nativeLink.bindAppLifecycle(),
          update: (BuildContext context, captureProvider, localRecordings, DeviceProvider? previous) =>
              (previous?..setProviders(captureProvider, localRecordings)) ??
              (DeviceProvider()..nativeLink.bindAppLifecycle()),
        ),
        ChangeNotifierProxyProvider<DeviceProvider, OnboardingProvider>(
          create: (context) => OnboardingProvider(),
          update: (BuildContext context, value, OnboardingProvider? previous) =>
              (previous?..setDeviceProvider(value)) ?? OnboardingProvider(),
        ),
        ListenableProvider(create: (context) => HomeProvider()),
        ChangeNotifierProxyProvider2<AppProvider, ConversationProvider, ConversationDetailProvider>(
          create: (context) => ConversationDetailProvider(),
          update: (BuildContext context, app, conversation, ConversationDetailProvider? previous) =>
              (previous?..setProviders(app, conversation)) ?? ConversationDetailProvider(),
        ),
        ChangeNotifierProxyProvider<AppProvider, AddAppProvider>(
          create: (context) => AddAppProvider(),
          update: (BuildContext context, value, AddAppProvider? previous) =>
              (previous?..setAppProvider(value)) ?? AddAppProvider(),
        ),
        ChangeNotifierProxyProvider<ConnectivityProvider, MemoriesProvider>(
          create: (context) => MemoriesProvider(),
          update: (context, connectivity, previous) =>
              (previous?..setConnectivityProvider(connectivity)) ?? MemoriesProvider(),
        ),
        ChangeNotifierProvider(create: (context) => UserProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => createProductionActionItemsProvider()),
        ChangeNotifierProxyProvider2<ConversationProvider, ActionItemsProvider, ConversationTaskPresenceProvider>(
          create: (_) => ConversationTaskPresenceProvider(),
          update: (_, conversations, tasks, previous) => previous!..bind(conversations, tasks),
        ),
        ChangeNotifierProvider(lazy: true, create: (context) => GoalsProvider()..init()),
        ChangeNotifierProvider(create: (context) => SyncProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => TaskIntegrationProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => IntegrationProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => MessagingChannelsProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => FolderProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => McpProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => PaymentMethodProvider()),
        ChangeNotifierProvider(create: (context) => VoiceRecorderProvider()..checkPendingRecording()),
        ChangeNotifierProvider(create: (context) => LocaleProvider()),
        ChangeNotifierProvider(create: (context) => AppearanceProvider()),
        ChangeNotifierProvider(create: (context) => AnnouncementProvider()),
        ChangeNotifierProvider(lazy: true, create: (context) => PhoneCallProvider()),
        ChangeNotifierProxyProvider3<CaptureProvider, ConversationProvider, ExternalAgentsProvider, WearDeviceProvider>(
          lazy: false,
          create: (context) => WearDeviceProvider(),
          update: (context, capture, conversations, externalAgents, previous) =>
              (previous ?? WearDeviceProvider())..bindProviders(capture, conversations, externalAgents: externalAgents),
        ),
      ],
      builder: (context, child) {
        final mode = context.watch<AppearanceProvider>().mode;
        final platformBrightness = WidgetsBinding.instance.platformDispatcher.platformBrightness;
        final brightness = resolveAppearanceBrightness(mode, platformBrightness);
        OmiColors.active = OmiColors.forBrightness(brightness);
        return WithForegroundTask(
          child: MaterialApp(
            debugShowCheckedModeBanner: F.env == Environment.dev,
            title: F.title,
            navigatorKey: MyApp.navigatorKey,
            navigatorObservers: [if (!PhysicalQualification.enabled) _performanceTelemetry],
            locale: context.watch<LocaleProvider>().locale,
            localizationsDelegates: const [
              AppLocalizations.delegate,
              GlobalMaterialLocalizations.delegate,
              GlobalWidgetsLocalizations.delegate,
              GlobalCupertinoLocalizations.delegate,
            ],
            supportedLocales: AppLocalizations.supportedLocales,
            theme: buildOmiTheme(brightness: Brightness.light),
            darkTheme: buildOmiTheme(brightness: Brightness.dark),
            themeMode: mode,
            builder: (context, child) {
              syncIntlDefaultLocale(Localizations.localeOf(context));
              ErrorWidget.builder = (errorDetails) {
                return CustomErrorWidget(errorMessage: errorDetails.exceptionAsString());
              };
              final isDark = brightness == Brightness.dark;
              final overlayStyle = (isDark ? SystemUiOverlayStyle.light : SystemUiOverlayStyle.dark).copyWith(
                statusBarColor: Colors.transparent,
                systemNavigationBarColor: OmiColors.surface0,
                systemNavigationBarDividerColor: Colors.transparent,
                systemNavigationBarIconBrightness: isDark ? Brightness.light : Brightness.dark,
                systemNavigationBarContrastEnforced: false,
              );
              SystemChrome.setSystemUIOverlayStyle(overlayStyle);
              Widget themedChild = KeyedSubtree(key: ValueKey(brightness), child: child!);
              if (Env.selfhosted && !kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
                themedChild = ColoredBox(
                  color: OmiColors.surface0,
                  child: SafeArea(
                    top: false,
                    left: false,
                    right: false,
                    child: ClipRect(child: themedChild),
                  ),
                );
              }
              final content = AnnotatedRegion<SystemUiOverlayStyle>(
                value: overlayStyle,
                child: themedChild,
              );
              final guidedContent = BluetoothGuidanceListener(child: content);
              return SessionReplayScope(
                child: PlatformService.isIOS && Env.posthogApiKey != null
                    ? RageClickContextTracker(child: guidedContent)
                    : guidedContent,
              );
            },
            home: TalkerWrapper(
              talker: Logger.instance.talker,
              options: const TalkerWrapperOptions(enableErrorAlerts: false, enableExceptionAlerts: false),
              child: const AppShell(),
            ),
          ),
        );
      },
    );
  }
}

class CustomErrorWidget extends StatelessWidget {
  final String errorMessage;

  const CustomErrorWidget({super.key, required this.errorMessage});

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            const Icon(Icons.error_outline, color: Colors.red, size: 50.0),
            const SizedBox(height: 10.0),
            Text(
              context.l10n.somethingWentWrong,
              textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 18.0, fontWeight: FontWeight.bold),
            ),
            const SizedBox(height: 10.0),
            Container(
              padding: const EdgeInsets.all(10),
              margin: const EdgeInsets.all(16),
              height: 200,
              decoration: BoxDecoration(
                color: const Color.fromARGB(255, 63, 63, 63),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(errorMessage, textAlign: TextAlign.start, style: const TextStyle(fontSize: 16.0)),
            ),
            const SizedBox(height: 10.0),
            SizedBox(
              width: 210,
              child: ElevatedButton(
                style: ElevatedButton.styleFrom(backgroundColor: Colors.red),
                onPressed: () {
                  Clipboard.setData(ClipboardData(text: errorMessage));
                  ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(context.l10n.errorCopied)));
                },
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Text(context.l10n.copyErrorMessage),
                    const SizedBox(width: 10),
                    const Icon(Icons.copy_rounded),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
