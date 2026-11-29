import 'package:flutter/material.dart';

/// A short-lived snackbar for the player screen. It floats at the top of the
/// screen so it never covers the controls at the bottom (the Bookmark chip),
/// and does not persist when it has an [action] (Flutter keeps those until
/// dismissed otherwise).
SnackBar playerSnackBar(
  BuildContext context,
  String text, {
  SnackBarAction? action,
  Duration duration = const Duration(seconds: 4),
}) {
  final mq = MediaQuery.of(context);
  final bottom = (mq.size.height - mq.padding.top - 96).clamp(
    0.0,
    double.infinity,
  );
  return SnackBar(
    content: Text(text),
    action: action,
    persist: false,
    duration: duration,
    behavior: SnackBarBehavior.floating,
    margin: EdgeInsets.fromLTRB(16, 0, 16, bottom),
  );
}
