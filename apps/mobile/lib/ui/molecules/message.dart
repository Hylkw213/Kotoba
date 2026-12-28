import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// Says something briefly (a snackbar), in place of the one before. With
/// [top] it floats at the top of the screen, where it can't cover the
/// player's controls. With an action it still goes away on its own.
void showMessage(
  BuildContext context,
  String text, {
  Key? key,
  String? actionLabel,
  VoidCallback? onAction,
  Duration duration = const Duration(seconds: 4),
  bool top = false,
}) {
  ScaffoldMessenger.of(context)
    ..hideCurrentSnackBar()
    ..showSnackBar(
      messageSnackBar(
        text,
        key: key,
        actionLabel: actionLabel,
        onAction: onAction,
        duration: duration,
        topOf: top ? context : null,
      ),
    );
}

/// The snackbar [showMessage] shows, for a caller that holds its own
/// [ScaffoldMessengerState] (one taken before an await). [topOf]: float it
/// at the top of that context's screen.
SnackBar messageSnackBar(
  String text, {
  Key? key,
  String? actionLabel,
  VoidCallback? onAction,
  Duration duration = const Duration(seconds: 4),
  BuildContext? topOf,
}) {
  EdgeInsets? margin;
  if (topOf != null) {
    final mq = MediaQuery.of(topOf);
    final bottom = (mq.size.height - mq.padding.top - 96).clamp(
      0.0,
      double.infinity,
    );
    margin = EdgeInsets.fromLTRB(Space.s7, 0, Space.s7, bottom);
  }
  return SnackBar(
    key: key,
    // Never the whole screen, whatever a book's name is (#189).
    content: Text(text, maxLines: 6, overflow: TextOverflow.ellipsis),
    action: actionLabel == null
        ? null
        : SnackBarAction(label: actionLabel, onPressed: onAction ?? () {}),
    persist: false,
    duration: duration,
    behavior: SnackBarBehavior.floating,
    margin: margin,
  );
}
