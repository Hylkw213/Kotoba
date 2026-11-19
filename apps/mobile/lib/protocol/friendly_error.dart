// Plain-language text for audiobook-preparation failures. Pure Dart.

/// A failure shown as [summary] with the raw text ([details]) behind a
/// "Details" expander.
class FriendlyError {
  const FriendlyError(this.summary, this.details);
  final String summary;

  /// The raw api message, null when there was none.
  final String? details;
}

const _generic = 'The audiobook could not be prepared on your computer.';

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
