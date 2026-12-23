import 'package:flutter/material.dart';

import '../protocol/models.dart';
import '../ui/ui.dart';

/// "46% done", from a job message like "synthesizing 2537/5510 chunks"
/// when it has one (the truer count), else [fraction].
String exportDoneText({String? message, required double fraction}) {
  final m = RegExp(r'(\d+)\s*/\s*(\d+)').firstMatch(message ?? '');
  final a = int.tryParse(m?.group(1) ?? ''),
      b = int.tryParse(m?.group(2) ?? '');
  final f = a != null && b != null && b > 0 ? a / b : fraction;
  return '${percentLabel(f)} done';
}

/// Asks before stopping an audiobook that is being prepared. True = stop it.
Future<bool> confirmStopExport(
  BuildContext context, {
  String? message,
  String? stage,
  required double fraction,
}) async {
  final assembling = stage == 'decoding' || stage == 'encoding';
  final ok = await showConfirmDialog(
    context,
    key: const Key('confirm-stop-export'),
    title: 'Stop preparing the audiobook?',
    message: assembling
        ? 'All the audio is already made; your computer is now putting '
              'the file together (${exportDoneText(message: message, fraction: fraction)}). '
              'The audio is kept, so starting it again is quick.'
        : '${exportDoneText(message: message, fraction: fraction)}; '
              "what's finished is kept, so starting it again resumes from here.",
    confirmLabel: 'Stop',
    confirmKey: const Key('stop-export'),
    cancelLabel: 'Keep going',
    cancelKey: const Key('keep-export'),
  );
  return ok == true;
}
