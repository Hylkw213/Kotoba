// Plain-language text for audiobook-preparation failures. Pure Dart.

import 'models.dart' show ApiException;

/// A failure shown as [summary] with the raw text ([details]) behind a
/// "Details" expander.
class FriendlyError {
  const FriendlyError(this.summary, this.details);
  final String summary;

  /// The raw api message, null when there was none.
  final String? details;
}

const _generic = 'The audiobook could not be prepared on your computer.';

/// Any 4xx/5xx from the desktop that has no better explanation.
const computerErrorText =
    "Kotoba on your computer couldn't do that. Try again; if it keeps "
    'happening, restart Kotoba on your computer.';

/// What went wrong with a small request: the computer said no, or it didn't
/// answer.
String requestErrorText(Object error) => error is ApiException
    ? computerErrorText
    : "Couldn't reach your computer. Check that it is on and connected.";

/// A saved audiobook file that the phone's player can't open.
const downloadUnreadableText =
    "This download couldn't be opened. Delete it and download it again.";

/// Pairing failed for a reason the person can't fix more precisely.
const pairFailedText =
    "Couldn't pair. Keep Kotoba open on your computer, on the same Wi-Fi, "
    'and scan the code again.';

/// Maps a raw export job error/message to something a person can act on.
FriendlyError friendlyExportError(String? raw) {
  final text = raw?.trim();
  final details = (text == null || text.isEmpty) ? null : text;
  final low = (details ?? '').toLowerCase();
  if (low.contains('could not reach engine') ||
      low.contains('name resolution') ||
      low.contains('connection refused') ||
      low.contains('engine') &&
          (low.contains('not running') || low.contains('unreachable'))) {
    return FriendlyError(
      "The voice engine isn't running on your computer. Open Kotoba there and try again.",
      details,
    );
  }
  if (low.contains('no space left') || low.contains('disk full')) {
    return FriendlyError('Your computer is out of disk space.', details);
  }
  if (low.contains('ffmpeg')) {
    return FriendlyError(
      "Your computer couldn't put the audiobook file together.",
      details,
    );
  }
  if (low.contains('cancel')) {
    return FriendlyError('Preparing the audiobook was stopped.', details);
  }
  return FriendlyError(_generic, details);
}
