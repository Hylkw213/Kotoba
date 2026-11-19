import 'package:flutter/material.dart';

import '../protocol/models.dart';

/// "2,537 of 5,510 parts done" from a job message like
/// "synthesizing 2537/5510 chunks", else the percentage.
String exportDoneText({String? message, required double fraction}) {
  final m = RegExp(r'(\d+)\s*/\s*(\d+)').firstMatch(message ?? '');
  if (m != null) {
    return '${_group(m.group(1)!)} of ${_group(m.group(2)!)} parts done';
  }
  return '${percentLabel(fraction)} done';
}

String _group(String digits) {
  final b = StringBuffer();
  for (var i = 0; i < digits.length; i++) {
    if (i > 0 && (digits.length - i) % 3 == 0) b.write(',');
    b.write(digits[i]);
  }
  return b.toString();
}

/// Asks before stopping an audiobook that is being prepared. True = stop it.
Future<bool> confirmStopExport(
  BuildContext context, {
  String? message,
  String? stage,
  required double fraction,
}) async {
  final assembling = stage == 'decoding' || stage == 'encoding';
  final ok = await showDialog<bool>(
    context: context,
    builder: (c) => AlertDialog(
      key: const Key('confirm-stop-export'),
      title: const Text('Stop preparing the audiobook?'),
      content: Text(
        assembling
            ? 'All the audio is already made; your computer is now putting '
                  'the file together (${exportDoneText(message: message, fraction: fraction)}). '
                  'The audio is kept, so starting it again is quick.'
            : '${exportDoneText(message: message, fraction: fraction)}; '
                  'finished parts are kept, so starting it again resumes from here.',
      ),
      actions: [
        TextButton(
          key: const Key('keep-export'),
          onPressed: () => Navigator.pop(c, false),
          child: const Text('Keep going'),
        ),
        FilledButton(
          key: const Key('stop-export'),
          onPressed: () => Navigator.pop(c, true),
          child: const Text('Stop'),
        ),
      ],
    ),
  );
  return ok == true;
}
