import 'dart:async';
import 'dart:convert';

import 'package:omi/utils/analytics/analytics_adapter.dart';

typedef OmiFlag = ({bool enabled, String? variant, String? payloadJson});

class PostHogAnalyticsAdapter
    implements
        AnalyticsResolvedFlagAdapter,
        AnalyticsAdapter,
        AnalyticsDeliveryAdapter,
        AnalyticsIdentityAdapter,
        AnalyticsFeatureFlagAdapter,
        AnalyticsBooleanFlagAdapter {
  PostHogAnalyticsAdapter({
    required this.apiKey,
    this.host = '',
    this.captureLifecycleEvents = false,
    this.debug = false,
    this.omiFlags,
  });

  final Future<Map<String, OmiFlag>?> Function()? omiFlags;
  Map<String, OmiFlag> _omi = const {};
  int _identityGeneration = 0;
  String? _flagIdentity;

  final String apiKey;
  final String host;
  final bool captureLifecycleEvents;
  final bool debug;

  void _identityChanged(String? identity, {bool reset = false}) {
    if (!reset && identity == _flagIdentity) return;
    _flagIdentity = identity;
    _identityGeneration++;
    _omi = const {};
  }

  @override
  bool get isInitialized => false;

  @override
  Future<void> init() async {}

  @override
  void identify({required String userId, Map<String, Object>? userProperties}) {
    _identityChanged(userId);
  }

  @override
  void alias({required String newUserId}) {}

  @override
  void track({required String eventName, Map<String, Object>? properties}) {}

  @override
  Future<void> deliver({required String eventName, required Map<String, Object> properties}) async {}

  @override
  bool isBooleanFeatureEnabledCached(String key) {
    final omi = _omi[key];
    if (omi != null) return omi.enabled && omi.variant == null;
    return false;
  }

  @override
  Future<bool> isBooleanFeatureEnabled(String key) async => isBooleanFeatureEnabledCached(key);

  @override
  Future<bool?> resolvedFeatureEnabled(String key) async => _omi[key]?.enabled;

  @override
  Future<bool> isFeatureEnabled(String key) async => _omi[key]?.enabled ?? false;

  @override
  Future<String?> getFeatureFlagVariant(String key) async {
    final omi = _omi[key];
    return omi?.enabled == true ? omi?.variant : null;
  }

  @override
  Future<bool> reloadFeatureFlags() async {
    final fetch = omiFlags;
    if (fetch == null) return false;
    final generation = _identityGeneration;
    try {
      final flags = await fetch();
      if (flags == null || generation != _identityGeneration) return false;
      _omi = Map.unmodifiable(flags);
      return true;
    } catch (_) {
      return false;
    }
  }

  @override
  Future<Object?> getFeatureFlagPayload(String key) async {
    final omi = _omi[key];
    if (omi != null) {
      final raw = omi.payloadJson;
      if (!omi.enabled || raw == null) return null;
      try {
        return jsonDecode(raw);
      } on FormatException {
        return raw;
      }
    }
    return null;
  }

  @override
  Future<String> settleIdentity(String? identity, {required bool reset}) async {
    _identityChanged(identity, reset: reset);
    return identity ?? 'selfhost';
  }

  @override
  void registerSuperProperties(Map<String, Object> properties) {}

  @override
  void setInteractionContext({String? screenName, required String target}) {}

  @override
  void enable() {}

  @override
  void disable() {}

  @override
  void reset() {
    _identityChanged(null, reset: true);
  }
}
