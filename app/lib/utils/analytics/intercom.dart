import 'dart:async';

class _NoopIntercom {
  const _NoopIntercom();

  Future<void> displayMessenger() async {}

  Future<void> displayMessageComposer(String message) async {}

  Future<void> displayArticle(String articleId) async {}
}

class IntercomManager {
  static final IntercomManager _instance = IntercomManager._internal();
  static IntercomManager get instance => _instance;

  IntercomManager._internal();

  final _NoopIntercom intercom = const _NoopIntercom();

  bool get isIntercomEnabled => false;

  factory IntercomManager() => _instance;

  Future<void> initIntercom() async {}

  Future<void> displayChargingArticle(String device) async {}

  Future<void> loginIdentifiedUser(String uid) async {}

  Future<void> loginUnidentifiedUser() async {}

  Future<void> displayEarnMoneyArticle() async {}

  Future<void> displayFirmwareUpdateArticle() async {}

  Future<void> logEvent(String eventName, {Map<String, dynamic>? metaData}) async {}

  Future<void> updateCustomAttributes(Map<String, dynamic> attributes) async {}

  Future<void> updateUser(String? email, String? name, String? uid) async {}

  Future<void> setUserAttributes() async {}

  Future<void> sendTokenToIntercom(String token) async {}
}
