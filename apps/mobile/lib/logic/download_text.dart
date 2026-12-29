// Wording and arithmetic for the progressive download's progress lines.
// Pure Dart.

/// 0.234 -> 23. Cut off, not rounded: 100 is only said of what is done, and
/// every screen says the same. (The bit extra: 0.29 * 100 is 28.999...)
int wholePercent(double f) => (f.clamp(0.0, 1.0) * 100 + 1e-6).floor();

/// 0.234 -> "23%".
String _pct(double f) => '${wholePercent(f)}%';

/// 1240 -> "1,240".
String groupedInt(int n) {
  final s = n.abs().toString();
  final b = StringBuffer();
  for (var i = 0; i < s.length; i++) {
    if (i > 0 && (s.length - i) % 3 == 0) b.write(',');
    b.write(s[i]);
  }
  return n < 0 ? '-$b' : b.toString();
}

/// "210 MB" / "1.2 GB" / "0 B".
String sizeText(int bytes) {
  const u = ['B', 'KB', 'MB', 'GB'];
  var v = bytes.toDouble();
  var i = 0;
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i++;
  }
  final digits = i == 0 || v >= 100 ? 0 : 1;
  return '${v.toStringAsFixed(digits)} ${u[i]}';
}

/// "1.2 MB/s".
String speedText(double bytesPerSecond) =>
    '${sizeText(bytesPerSecond.round())}/s';

/// "about 3 min left", "less than a minute left", "about 2 h 10 min left".
String timeLeftText(Duration d) {
  if (d.inSeconds < 60) return 'less than a minute left';
  final mins = (d.inSeconds / 60).round();
  if (mins < 60) return 'about $mins min left';
  final h = mins ~/ 60, m = mins % 60;
  return m == 0 ? 'about $h h left' : 'about $h h $m min left';
}

/// Rolling transfer rate over the last [window].
class SpeedMeter {
  SpeedMeter({this.window = const Duration(seconds: 20)});
  final Duration window;
  final _samples = <(DateTime, int)>[];

  void add(int bytes, DateTime now) {
    _samples.add((now, bytes));
    _trim(now);
  }

  void _trim(DateTime now) {
    while (_samples.isNotEmpty && now.difference(_samples.first.$1) > window) {
      _samples.removeAt(0);
    }
  }

  void reset() => _samples.clear();

  /// Bytes per second over the window; null with too little data.
  double? rate(DateTime now) {
    _trim(now);
    if (_samples.length < 2) return null;
    final first = _samples.first.$1;
    final secs = now.difference(first).inMilliseconds / 1000;
    if (secs < 1) return null;
    final total = _samples.fold<int>(0, (a, s) => a + s.$2);
    return total / secs;
  }
}

/// What a book's chunk download looks like to the user.
class ChunkProgress {
  const ChunkProgress({
    required this.saved,
    required this.total,
    required this.bytes,
    required this.preparing,
    this.bytesPerSecond,
    this.readyToFetch = 0,
    this.avgChunkBytes = 0,
    this.computerKnown = true,
  });

  /// Parts saved on the phone / parts in the book (skipped ones excluded).
  final int saved;
  final int total;
  final int bytes;

  /// Parts the computer has not synthesized yet.
  final int preparing;

  /// Whether the computer was asked since the app started; else [preparing]
  /// is only what isn't on the phone.
  final bool computerKnown;

  /// Current transfer rate; null when nothing is transferring.
  final double? bytesPerSecond;

  /// Parts ready on the computer and not on the phone yet.
  final int readyToFetch;
  final int avgChunkBytes;

  bool get complete => total > 0 && saved >= total;
  double get fraction => total == 0 ? 0 : (saved / total).clamp(0.0, 1.0);

  Duration? get timeLeft {
    final r = bytesPerSecond;
    if (r == null || r <= 0 || readyToFetch <= 0 || avgChunkBytes <= 0) {
      return null;
    }
    return Duration(seconds: (readyToFetch * avgChunkBytes / r).ceil());
  }
}

/// "210 MB · your computer is 44% done" and, while transferring,
/// "· 1.2 MB/s · about 2 min left" (the time only once the computer has
/// prepared everything). How much of the book is saved is the row's ring,
/// so it isn't repeated here; percentages, not counts, either way.
/// [lastKnown]: the computer is out of reach or isn't asked (paused), so its
/// share is as last seen.
String chunkProgressText(ChunkProgress p, {bool lastKnown = false}) {
  final parts = <String>[sizeText(p.bytes)];
  if (p.preparing > 0 && p.total > 0 && p.computerKnown) {
    final done = (p.total - p.preparing) / p.total;
    parts.add(
      lastKnown
          ? 'your computer was ${_pct(done)} done'
          : 'your computer is ${_pct(done)} done',
    );
  }
  final r = p.bytesPerSecond;
  if (r != null && r > 0) {
    parts.add(speedText(r));
    // The estimate only covers parts already ready on the computer, so it
    // would mislead while it is still preparing others.
    final left = p.preparing > 0 ? null : p.timeLeft;
    if (left != null) parts.add(timeLeftText(left));
  }
  return parts.join(' · ');
}

/// The hint under a book's download progress. "It keeps going" only while
/// that is true (not paused, not waiting for the computer to be in reach).
String bookDownloadHint({required bool keepsGoing}) => keepsGoing
    ? 'You can leave this screen; it keeps going. What you have saved plays without a connection.'
    : 'What you have saved plays without a connection.';

/// Under a book that is coming to the phone in another voice.
const newVoiceHint =
    'The voice you have keeps playing until the new one is complete. '
    'Until then the book takes extra space.';

/// The same, when the computer could not make all of the new voice.
const newVoiceFailedHint =
    'Your computer could not make some parts of the new voice, so the voice '
    'you have stays.';

/// Under a book whose text changed on the computer (read again, or other
/// parts left out), while its audio comes to the phone again.
const newTextHint =
    'The book changed on your computer. The version you have keeps playing '
    'until the new one is complete. Until then the book takes extra space.';

/// The same, when the computer could not make all of it.
const newTextFailedHint =
    'Your computer could not make some parts of the new version, so the one '
    'you have stays.';

/// A paused book that was deleted on the computer.
const goneFromComputerHint =
    'No longer on your computer. What is saved here still plays.';

/// Shown while a download cannot write because the phone is full.
const storageFullHeadline = 'Phone storage is full';
const storageFullHint =
    'Free up space to keep saving; what is already saved still plays.';
const storageFullText = 'Phone storage is full. $storageFullHint';

/// "312.0 MB": a byte count for file sizes; empty for null.
String formatBytes(int? b) {
  if (b == null) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  var v = b.toDouble();
  var i = 0;
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024;
    i++;
  }
  return '${v.toStringAsFixed(i == 0 ? 0 : 1)} ${u[i]}';
}

/// A book waiting for one of the phone's download slots: "Queued · next
/// up" / "Queued · 3rd in line · 4 books download at a time".
String queuedText(int? place, int max) {
  final where = switch (place) {
    null => null,
    1 => 'next up',
    final n => '${ordinal(n)} in line',
  };
  return ['Queued', ?where, '$max books download at a time'].join(' · ');
}

/// 1 -> "1st", 2 -> "2nd", 11 -> "11th", 23 -> "23rd".
String ordinal(int n) {
  final teen = n % 100 >= 11 && n % 100 <= 13;
  final suffix = teen
      ? 'th'
      : switch (n % 10) {
          1 => 'st',
          2 => 'nd',
          3 => 'rd',
          _ => 'th',
        };
  return '$n$suffix';
}
