import 'package:flutter/widgets.dart';

class SessionReplay {
  SessionReplay();

  static final SessionReplay instance = SessionReplay();
  static const throttleDelay = Duration(seconds: 2);
  static bool get configured => false;

  bool get recording => false;

  void attach() {}

  void detach() {}

  set appReview(bool? value) {}

  set foreground(bool value) {}
}

class SessionReplayScope extends StatelessWidget {
  const SessionReplayScope({super.key, required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) => child;
}
