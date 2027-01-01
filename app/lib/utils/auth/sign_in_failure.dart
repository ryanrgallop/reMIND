import 'dart:async';
import 'dart:io';

import 'package:omi/utils/analytics/registry/events.g.dart';

SignInStartedProvider? signInProvider(String provider) {
  return switch (provider) {
    'apple' => SignInStartedProvider.apple,
    'google' => SignInStartedProvider.google,
    _ => null,
  };
}

SignInFailedProvider? signInFailedProvider(String provider) {
  return switch (provider) {
    'apple' => SignInFailedProvider.apple,
    'google' => SignInFailedProvider.google,
    _ => null,
  };
}

SignInFailureDetailProvider? signInFailureDetailProvider(String provider) {
  return switch (provider) {
    'apple' => SignInFailureDetailProvider.apple,
    'google' => SignInFailureDetailProvider.google,
    _ => null,
  };
}

List<RegisteredEvent> signInFailureEvents(String provider, {Object? error, bool cancelled = false}) {
  final failed = signInFailedProvider(provider);
  final detail = signInFailureDetailProvider(provider);
  if (failed == null || detail == null) return const [];
  return [
    SignInFailed(
      provider: failed,
      errorClass: cancelled || error == null ? SignInFailedErrorClass.cancelled : classifySignInFailure(error),
    ),
    if (error != null) SignInFailureDetail(provider: detail, errorCode: classifySignInFailureCode(error)),
  ];
}

class AppleIdentityTokenMissing implements Exception {
  const AppleIdentityTokenMissing();
}

bool isSignInCancellation(Object error) => false;

SignInFailedErrorClass classifySignInFailure(Object error) {
  if (error is AppleIdentityTokenMissing) return SignInFailedErrorClass.credential;
  if (error is SocketException || error is TimeoutException || error is HttpException) {
    return SignInFailedErrorClass.network;
  }
  return SignInFailedErrorClass.unknown;
}

SignInFailureDetailErrorCode classifySignInFailureCode(Object error) {
  if (error is AppleIdentityTokenMissing) return SignInFailureDetailErrorCode.appleMissingIdentityToken;
  if (error is TimeoutException) return SignInFailureDetailErrorCode.timeout;
  if (error is SocketException || error is HttpException) return SignInFailureDetailErrorCode.network;
  return SignInFailureDetailErrorCode.other;
}
