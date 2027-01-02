// User-facing names for the audiobook file formats. Pure Dart.
import '../ui/atoms/own_direction.dart';

/// Long form, for choices: "Audiobook (M4B, with chapters)" / "MP3".
String formatLabel(String format) => switch (format.toLowerCase()) {
  'm4b' => 'Audiobook (M4B, with chapters)',
  'mp3' => 'MP3',
  final f => f.toUpperCase(),
};

/// Short form, for chips and one-line rows: "Audiobook" / "MP3".
String formatShort(String format) => switch (format.toLowerCase()) {
  'm4b' => 'Audiobook',
  'mp3' => 'MP3',
  final f => f.toUpperCase(),
};

/// "under a minute", "24 m", "1 h 05 m".
String hoursMinutes(int ms) {
  final m = (ms / 60000).round();
  if (m < 1) return 'under a minute';
  final h = m ~/ 60, r = m % 60;
  return h == 0 ? '$r m' : '$h h ${r.toString().padLeft(2, '0')} m';
}

/// [name] in quotes, for messages: “The Mill and the River”. A long one is
/// cut to about [max] characters with "…", so it can't fill the screen.
String quoted(String name, {int max = 60}) {
  final r = name.trim().runes;
  if (r.length <= max) return '“${ownDirection(name.trim())}”';
  return '“${ownDirection('${String.fromCharCodes(r.take(max - 1)).trimRight()}…')}”';
}
