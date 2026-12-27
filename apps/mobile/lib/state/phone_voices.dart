import 'dart:async';

import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../logic/prepare_estimate.dart';
import '../phone_speaker.dart';

/// When Android's own voice reads a book (Settings > Listening).
enum PhoneVoiceMode {
  off('Off'),
  auto("When the computer's audio isn't available"),
  always('Always');

  const PhoneVoiceMode(this.label);
  final String label;
}

/// Why the phone voice can't read a book.
enum PhoneVoiceProblem {
  noEngine,
  noVoice,

  /// The engine keeps failing.
  failed;

  String message(String? language) => switch (this) {
    noEngine => 'This phone has no text-to-speech engine to read with.',
    noVoice => switch (spokenLanguage(language)) {
      null => 'This phone has no offline voice.',
      final l => 'This phone has no offline voice for ${languageName(l)}.',
    },
    failed => "The phone's voice stopped working. Trying again…",
  };
}

/// Android's voices and the user's choices about them. Phone only: none of
/// this syncs to the computer.
class PhoneVoices extends ChangeNotifier with WidgetsBindingObserver {
  PhoneVoices({required this._prefs, required this.speaker});
  final SharedPreferences _prefs;
  final PhoneSpeaker speaker;

  static const _modeKey = 'phone_voice.mode';

  PhoneVoiceMode get mode =>
      PhoneVoiceMode.values.asNameMap()[_prefs.getString(_modeKey)] ??
      PhoneVoiceMode.auto;

  Future<void> setMode(PhoneVoiceMode m) async {
    await _prefs.setString(_modeKey, m.name);
    notifyListeners();
  }

  /// What the phone has; null until [load] ran.
  AndroidVoices? get found => _found;
  AndroidVoices? _found;
  Future<AndroidVoices>? _loading;

  /// Asks Android for its voices, once ([refresh] asks again).
  Future<AndroidVoices> load() {
    final f = _found;
    // A phone without voices is asked again: one may have been installed.
    if (f != null && f.voices.isNotEmpty) return Future.value(f);
    return _ask();
  }

  /// [load] for a book in [language]. Without a voice for it Android is asked
  /// again: it downloads a voice in the background, long after the user came
  /// back from its settings.
  Future<void> loadFor(String? language) async {
    final before = _found;
    await load();
    if (identical(_found, before) && voiceFor(language) == null) await _ask();
  }

  Future<AndroidVoices> _ask() {
    return _loading ??= () async {
      try {
        final v = await speaker.voices();
        _found = v;
        notifyListeners();
        return v;
      } finally {
        _loading = null;
      }
    }();
  }

  Future<void> refresh() async {
    await _loading;
    _found = null;
    await load();
  }

  /// Picks up voices installed in Android's settings on the way back.
  void attachLifecycle() => WidgetsBinding.instance.addObserver(this);

  bool _leftForSettings = false;

  Future<bool> openSettings() {
    _leftForSettings = true;
    return speaker.openSettings();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed || !_leftForSettings) return;
    _leftForSettings = false;
    unawaited(() async {
      await speaker.reset(); // the engine itself may have been changed
      await refresh();
    }());
  }

  /// A book's [tag] as a language to pick voices by: null when it names
  /// none ("und", "mul", a mistyped code...), so the book is read by the
  /// default voice instead of by none (#188). A tag a voice here has counts
  /// whatever it is.
  String? languageOf(String? tag) {
    if (tag == null) return null;
    for (final v in _found?.voices ?? const <AndroidVoice>[]) {
      if (sameLanguage(v.language, tag)) return tag;
    }
    return spokenLanguage(tag);
  }

  /// The voices that can read a book in [language] (all when unknown).
  List<AndroidVoice> voicesFor(String? language) {
    final l = languageOf(language);
    return [
      for (final v in _found?.voices ?? const <AndroidVoice>[])
        if (l == null || sameLanguage(v.language, l)) v,
    ];
  }

  String _voiceKey(String? language) =>
      'phone_voice.voice.${primaryLanguage(languageOf(language)) ?? 'any'}';

  /// The voice that reads books in [tag]: the chosen one, else the one
  /// set in Android, else the best there is. Null when there is none (or
  /// before [load]).
  AndroidVoice? voiceFor(String? tag) {
    final language = languageOf(tag);
    final all = voicesFor(language);
    if (all.isEmpty) return null;
    for (final id in [
      _prefs.getString(_voiceKey(language)),
      _found?.defaultId,
    ]) {
      for (final v in all) {
        if (v.id == id) return v;
      }
    }
    // The book's own region first ("en-GB"), then quality.
    int score(AndroidVoice v) =>
        v.quality + (v.language == language ? 1000 : 0);
    return all.reduce((a, b) => score(b) > score(a) ? b : a);
  }

  Future<void> setVoice(String? language, String voiceId) async {
    await _prefs.setString(_voiceKey(language), voiceId);
    notifyListeners();
  }

  static const _booksKey = 'phone_voice.books';
  static const _preparedKey = 'phone_voice.prepared_books';

  /// What the user picked for this book in the player: the phone voice
  /// (true), over audio that may be there, or prepared audio (false), over
  /// [PhoneVoiceMode.always]. Null: nothing, [mode] decides.
  bool? choiceFor(String docId) {
    bool has(String key) =>
        (_prefs.getStringList(key) ?? const []).contains(docId);
    if (mode == PhoneVoiceMode.off) return null;
    return has(_booksKey)
        ? true
        : has(_preparedKey)
        ? false
        : null;
  }

  Future<void> choose(String docId, {required bool phone}) async {
    Future<void> put(String key, bool on) async {
      final books = {...?_prefs.getStringList(key)};
      if (on ? !books.add(docId) : !books.remove(docId)) return;
      await _prefs.setStringList(key, books.toList());
    }

    await put(_booksKey, phone);
    await put(_preparedKey, !phone && mode == PhoneVoiceMode.always);
  }

  /// What keeps the phone from reading [language], once [load] ran.
  PhoneVoiceProblem? problemFor(String? language) => _found == null
      ? null
      : !_found!.hasEngine
      ? PhoneVoiceProblem.noEngine
      : voiceFor(language) == null
      ? PhoneVoiceProblem.noVoice
      : null;

  /// "Voice 2", numbered among the voices of the same region: Android's own
  /// names ("en-us-x-iol-local") say nothing.
  String nameOf(AndroidVoice v) {
    final same = [
      for (final o in _found?.voices ?? const <AndroidVoice>[])
        if (o.language == v.language) o.id,
    ];
    final i = same.indexOf(v.id);
    return same.length < 2 || i < 0 ? v.label : '${v.label}, voice ${i + 1}';
  }

  /// Characters a second [voiceId] speaks, measured the first time it reads:
  /// keeps the estimated length of a book from moving as it plays.
  double? rateOf(String voiceId) =>
      _prefs.getDouble('phone_voice.rate.$voiceId');
  void learnRate(String voiceId, double charsPerSecond) {
    if (rateOf(voiceId) != null || !charsPerSecond.isFinite) return;
    unawaited(_prefs.setDouble('phone_voice.rate.$voiceId', charsPerSecond));
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}

/// What a voice says when its play button is tapped, in its own language;
/// null for a language not listed.
String? sampleSentence(String language) => _samples[primaryLanguage(language)];

const _samples = {
  'da': 'Sådan lyder denne stemme, når den læser din bog højt.',
  'de': 'So klingt diese Stimme, wenn sie dir dein Buch vorliest.',
  'en': 'This is how this voice sounds when it reads your book.',
  'es': 'Así suena esta voz cuando te lee tu libro.',
  'fr': 'Voici comment sonne cette voix quand elle lit votre livre.',
  'it': 'Ecco come suona questa voce quando legge il tuo libro.',
  'nl': 'Zo klinkt deze stem als ze je boek voorleest.',
  'no': 'Slik høres denne stemmen ut når den leser boken din.',
  'pl': 'Tak brzmi ten głos, gdy czyta twoją książkę.',
  'pt': 'É assim que esta voz soa quando lê o seu livro.',
  'sv': 'Så här låter den här rösten när den läser din bok.',
};
