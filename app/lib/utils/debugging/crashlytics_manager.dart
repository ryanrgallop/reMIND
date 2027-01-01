import 'dart:async';

import 'package:flutter/material.dart';

class CrashlyticsManager {
  static final CrashlyticsManager _instance = CrashlyticsManager._internal();
  static CrashlyticsManager get instance => _instance;

  CrashlyticsManager._internal();

  factory CrashlyticsManager() => _instance;

  static Future<void> init() async {}

  static Future<void> applyBuildProvenanceKeys() async {}

  void identifyUser(String email, String name, String userId) {}

  void logInfo(String message) {}

  void logError(String message) {}

  void logWarn(String message) {}

  void logDebug(String message) {}

  void logVerbose(String message) {}

  void setUserAttribute(String key, String value) {}

  void setEnabled(bool isEnabled) {}

  Future<void> reportCrash(
    Object exception,
    StackTrace stackTrace, {
    Map<String, String>? userAttributes,
  }) async {}

  Future<void> reportNonFatal(
    Object exception,
    StackTrace stackTrace, {
    Map<String, String> userAttributes = const {},
  }) async {}

  NavigatorObserver? getNavigatorObserver() => null;

  bool get isSupported => false;
}
