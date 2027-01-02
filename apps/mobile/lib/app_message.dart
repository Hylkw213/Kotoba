import 'package:flutter/material.dart';

import 'ui/ui.dart';

/// For messages that don't belong to a screen (a file opened with Kotoba).
final appMessenger = GlobalKey<ScaffoldMessengerState>();

/// The messenger for an answer that took a while: [page]'s, taken before the
/// wait, or the app's once that page is closed.
ScaffoldMessengerState? messengerAfter(ScaffoldMessengerState? page) =>
    page != null && page.mounted ? page : appMessenger.currentState;

/// Shows [text] on whatever screen is open, after the first frame.
void showAppMessage(String text) =>
    (WidgetsBinding.instance..ensureVisualUpdate()).addPostFrameCallback((_) {
      appMessenger.currentState?.showSnackBar(
        messageSnackBar(text, duration: const Duration(seconds: 6)),
      );
    }, debugLabel: 'showAppMessage');
