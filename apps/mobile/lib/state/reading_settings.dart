import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart' show mapEquals;
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../platform.dart' show setAppNightMode;
import '../player/logic/pacing.dart' show Pace;

enum ReadingFont { sans, serif }

enum LineSpacing {
  compact(1.4),
  normal(1.6),
  open(2);

  const LineSpacing(this.height);

  /// Line height, as a multiple of the text size.
  final double height;
}

/// Language learning (#325): silence after each sentence, to say it yourself.
/// [off]: only the breath that belongs to the pace; [none]: not that either.
enum PauseAfter { off, none, short, length, untilPlay }

enum HighlightStrength { subtle, normal, strong }

/// How the read-along text looks, for every book. Same names and choices as
/// the desktop's (`apps/web/src/store/reading.ts`), but never synced: a
/// phone and a monitor need different sizes. The defaults are the look the
/// text has without any of this.
@immutable
class ReadingSettings {
  const ReadingSettings({
    this.size = 100,
    this.spacing = LineSpacing.normal,
    this.font = ReadingFont.sans,
    this.highlightSentence = true,
    this.highlightWord = true,
    this.strength = HighlightStrength.normal,
    this.translation = true,
    this.tapWords = true,
    this.paces = const {},
    this.pauseAfter = PauseAfter.off,
    this.repeat = 1,
    this.bilingual = false,
  });

  static const sizeMin = 80, sizeMax = 200, sizeStep = 10;

  /// Percent of the normal size, on top of Android's own font size.
  final int size;
  final LineSpacing spacing;
  final ReadingFont font;
  final bool highlightSentence;
  final bool highlightWord;
  final HighlightStrength strength;

  /// Language learning (#325): a paired book's translation under each part
  /// of the text, and a tap on a word looks it up instead of reading there.
  final bool translation, tapWords;

  /// How fast the books of a language being learned are read, by language.
  final Map<String, Pace> paces;
  Pace paceOf(String? language) => paces[language] ?? Pace.normal;

  /// How a book in a language being learned is listened to: a pause after
  /// each sentence, how often it is said, its translation read out after it.
  final PauseAfter pauseAfter;
  final int repeat;
  final bool bilingual;

  /// Changes exactly when the text has to be laid out again.
  Object get layoutKey => (size, spacing, font, translation);

  ReadingSettings copyWith({
    int? size,
    LineSpacing? spacing,
    ReadingFont? font,
    bool? highlightSentence,
    bool? highlightWord,
    HighlightStrength? strength,
    bool? translation,
    bool? tapWords,
    Map<String, Pace>? paces,
    PauseAfter? pauseAfter,
    int? repeat,
    bool? bilingual,
  }) => ReadingSettings(
    size: (size ?? this.size).clamp(sizeMin, sizeMax),
    spacing: spacing ?? this.spacing,
    font: font ?? this.font,
    highlightSentence: highlightSentence ?? this.highlightSentence,
    highlightWord: highlightWord ?? this.highlightWord,
    strength: strength ?? this.strength,
    translation: translation ?? this.translation,
    tapWords: tapWords ?? this.tapWords,
    paces: paces ?? this.paces,
    pauseAfter: pauseAfter ?? this.pauseAfter,
    repeat: (repeat ?? this.repeat).clamp(1, 3),
    bilingual: bilingual ?? this.bilingual,
  );

  Map<String, Object> toJson() => {
    'size': size,
    'spacing': spacing.name,
    'font': font.name,
    'highlightSentence': highlightSentence,
    'highlightWord': highlightWord,
    'strength': strength.name,
    'translation': translation,
    'tapWords': tapWords,
    'paces': {for (final e in paces.entries) e.key: e.value.name},
    'pauseAfter': pauseAfter.name,
    'repeat': repeat,
    'bilingual': bilingual,
  };

  /// Whatever is stored, as valid settings: anything unknown is the default.
  factory ReadingSettings.parse(String? raw) {
    Object? v;
    try {
      v = jsonDecode(raw ?? '{}');
    } catch (_) {
      // Not JSON: the defaults.
    }
    if (v is! Map) return const ReadingSettings();
    final size = v['size'], repeat = v['repeat'], paces = v['paces'];
    return const ReadingSettings().copyWith(
      size: size is int ? size : null,
      spacing: LineSpacing.values.asNameMap()[v['spacing']],
      font: ReadingFont.values.asNameMap()[v['font']],
      highlightSentence: v['highlightSentence'] != false,
      highlightWord: v['highlightWord'] != false,
      strength: HighlightStrength.values.asNameMap()[v['strength']],
      translation: v['translation'] != false,
      tapWords: v['tapWords'] != false,
      paces: {
        if (paces is Map)
          for (final e in paces.entries)
            if (Pace.values.asNameMap()[e.value] case final p?) '${e.key}': p,
      },
      pauseAfter: PauseAfter.values.asNameMap()[v['pauseAfter']],
      repeat: repeat is int ? repeat : null,
      bilingual: v['bilingual'] == true,
    );
  }

  @override
  bool operator ==(Object other) =>
      other is ReadingSettings &&
      other.layoutKey == layoutKey &&
      other.highlightSentence == highlightSentence &&
      other.highlightWord == highlightWord &&
      other.strength == strength &&
      other.tapWords == tapWords &&
      mapEquals(other.paces, paces) &&
      other.pauseAfter == pauseAfter &&
      other.repeat == repeat &&
      other.bilingual == bilingual;

  @override
  int get hashCode => Object.hash(
    layoutKey,
    highlightSentence,
    highlightWord,
    strength,
    tapWords,
    Object.hashAllUnordered([
      for (final e in paces.entries) Object.hash(e.key, e.value),
    ]),
    pauseAfter,
    repeat,
    bilingual,
  );
}

/// The reading settings and the app's theme, kept on this phone. Read before
/// the first frame, so nothing opens in the old look first.
class ReadingPrefs extends ChangeNotifier {
  ReadingPrefs(this._prefs)
    : _reading = ReadingSettings.parse(_prefs.getString(_readingKey)),
      _theme =
          ThemeMode.values.asNameMap()[_prefs.getString(_themeKey)] ??
          ThemeMode.system;

  static const _readingKey = 'reading';

  /// Also read by `MainActivity.kt`, before Flutter has drawn anything.
  static const _themeKey = 'theme_mode';

  final SharedPreferences _prefs;

  ReadingSettings get reading => _reading;
  ReadingSettings _reading;
  set reading(ReadingSettings v) {
    if (v == _reading) return;
    _reading = v;
    notifyListeners();
    unawaited(_prefs.setString(_readingKey, jsonEncode(v.toJson())));
  }

  /// For the whole app.
  ThemeMode get theme => _theme;
  ThemeMode _theme;
  set theme(ThemeMode v) {
    if (v == _theme) return;
    _theme = v;
    notifyListeners();
    unawaited(_prefs.setString(_themeKey, v.name));
    unawaited(setAppNightMode(v.name));
  }

  bool get isDefault =>
      _reading == const ReadingSettings() && _theme == ThemeMode.system;

  void reset() {
    reading = const ReadingSettings();
    theme = ThemeMode.system;
  }
}
