import 'package:flutter/material.dart';

/// Asks before doing something: a title, why, Cancel and the action. True
/// when the person chose the action. [destructive] paints the action red
/// (it deletes or removes something). Every yes/no question in the app is
/// this one dialog.
Future<bool> showConfirmDialog(
  BuildContext context, {
  Key? key,
  required String title,
  required String message,
  required String confirmLabel,
  String cancelLabel = 'Cancel',
  Key? confirmKey,
  Key? cancelKey,
  bool destructive = false,
}) async {
  final ok = await showDialog<bool>(
    context: context,
    builder: (c) {
      final cs = Theme.of(c).colorScheme;
      return AlertDialog(
        key: key,
        title: Text(title),
        content: Text(message),
        // A long title in a large font: the buttons stay in reach.
        scrollable: true,
        actions: [
          TextButton(
            key: cancelKey,
            onPressed: () => Navigator.pop(c, false),
            child: Text(cancelLabel),
          ),
          FilledButton(
            key: confirmKey,
            style: destructive
                ? FilledButton.styleFrom(
                    backgroundColor: cs.error,
                    foregroundColor: cs.onError,
                  )
                : null,
            onPressed: () => Navigator.pop(c, true),
            child: Text(confirmLabel),
          ),
        ],
      );
    },
  );
  return ok == true;
}
