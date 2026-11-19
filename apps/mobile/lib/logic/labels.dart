// User-facing names for the audiobook file formats. Pure Dart.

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
